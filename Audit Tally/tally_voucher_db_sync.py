"""Save the per-voucher Tally list into the LNPI `audit_tally_vouchers` table.

The Audit Dashboard's voucher compare reads this table and puts every app record next to
its Tally voucher, flagging amount differences and vouchers missing on either side.

Use it from the Tally audit helper that already fetches Tally values. Add these two lines
at the bottom of that script, just above `if __name__ == "__main__":`

    from tally_voucher_db_sync import wrap_persist
    persist_audit_snapshot = wrap_persist(persist_audit_snapshot)

Every time the helper saves its audit snapshot (auto-fetch, --once or an API request), the
vouchers it fetched are saved as well, and the result gains a `tallyVoucherRows` count.

It reads the same DB settings as the helper (LNPI_DB_* or DB_* variables, or the
tally_audit_dashboard_helper.env file next to this script).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

try:
    import pymysql
except ImportError:  # pragma: no cover - reported at runtime
    pymysql = None

LOGGER = logging.getLogger("tally_audit_dashboard_helper")

# Dashboard field -> Tally voucher type, same as the audit helper.
VOUCHER_TYPES = {
    "invoiceValueTally": "Purchase",
    "consumptionValueTally": "Consumption Journal",
    "manufacturingValueTally": "Manufacturing Journal",
    "saleValueTally": "Sales",
    "debitNoteTally": "Debit Note",
}
KNOWN_VOUCHER_TYPES = set(VOUCHER_TYPES.values())

DDL = """
    CREATE TABLE IF NOT EXISTS `audit_tally_vouchers` (
      `id` VARCHAR(64) PRIMARY KEY,
      `voucherType` VARCHAR(100) NOT NULL,
      `voucherNumber` VARCHAR(255),
      `voucherDate` VARCHAR(20),
      `reference` VARCHAR(255),
      `party` VARCHAR(255),
      `narration` TEXT,
      `masterId` VARCHAR(64),
      `guid` VARCHAR(255),
      `mrr` VARCHAR(100),
      `amount` DECIMAL(15,2) NOT NULL DEFAULT 0,
      `fetchedAt` VARCHAR(50),
      `updatedBy` VARCHAR(255),
      `updateTimestamp` VARCHAR(255),
      KEY `idx_audit_tally_vouchers_type_date` (`voucherType`, `voucherDate`)
    )
"""

INSERT_SQL = """
    INSERT INTO `audit_tally_vouchers`
      (id, voucherType, voucherNumber, voucherDate, reference, party, narration, masterId, guid, mrr, amount,
       fetchedAt, updatedBy, updateTimestamp)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON DUPLICATE KEY UPDATE
      voucherType = VALUES(voucherType), voucherNumber = VALUES(voucherNumber), voucherDate = VALUES(voucherDate),
      reference = VALUES(reference), party = VALUES(party), narration = VALUES(narration),
      masterId = VALUES(masterId), guid = VALUES(guid), mrr = VALUES(mrr), amount = VALUES(amount),
      fetchedAt = VALUES(fetchedAt), updatedBy = VALUES(updatedBy), updateTimestamp = VALUES(updateTimestamp)
"""


def to_iso_date(value: Any) -> str:
    """YYYY-MM-DD from YYYYMMDD, YYYY-MM-DD or DD/MM/YYYY; empty string if unreadable."""
    text = str(value or "").strip()
    if re.fullmatch(r"\d{8}", text):
        return f"{text[0:4]}-{text[4:6]}-{text[6:8]}"
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text[:10], fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def _money(value: Any) -> float:
    try:
        return round(float(value or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def _row_id(voucher_type: str, detail: dict[str, Any], voucher_date: str) -> str:
    identity = (
        detail.get("masterId")
        or detail.get("guid")
        or f"{detail.get('voucherNumber')}|{voucher_date}|{_money(detail.get('amount'))}"
    )
    return hashlib.sha1(f"{voucher_type}|{identity}".encode("utf-8")).hexdigest()


def _audit_voucher_type(detail: dict[str, Any]) -> str:
    """The audited type (Purchase, Sales, ...) for a voucher, also for Tally sub-types.

    The helper reports the voucher's own Tally type, which can be a child type such as
    "Purchase GST"; that voucher belongs to the Purchase audit.
    """
    for key in ("auditVoucherType", "voucherType"):
        name = str(detail.get(key) or "").strip()
        if name in KNOWN_VOUCHER_TYPES:
            return name
        lowered = name.lower()
        for known in sorted(KNOWN_VOUCHER_TYPES, key=len, reverse=True):
            if lowered.startswith(known.lower()):
                return known
    return ""


def _fetched_ranges(result: dict[str, Any], details_by_type: dict[str, list[str]]) -> dict[str, tuple[str, str]]:
    """Date range fetched for each voucher type, used to clear old rows before inserting.

    Prefers the helper's voucherRanges, then auditStatus.fetchedFrom (to today), then the
    first and last voucher date actually received.
    """
    voucher_ranges = result.get("voucherRanges") if isinstance(result.get("voucherRanges"), dict) else {}
    audit_status = result.get("auditStatus") if isinstance(result.get("auditStatus"), dict) else {}
    today = datetime.now().strftime("%Y-%m-%d")
    ranges: dict[str, tuple[str, str]] = {}
    for field, voucher_type in VOUCHER_TYPES.items():
        explicit = voucher_ranges.get(field) if isinstance(voucher_ranges.get(field), dict) else {}
        date_from = to_iso_date(explicit.get("dateFrom"))
        date_to = to_iso_date(explicit.get("dateTo"))
        if not date_from:
            status = audit_status.get(field) if isinstance(audit_status.get(field), dict) else {}
            date_from = to_iso_date(status.get("fetchedFrom"))
            date_to = date_to or (today if date_from else "")
        if not date_from:
            dates = sorted(details_by_type.get(voucher_type, []))
            if dates:
                date_from, date_to = dates[0], dates[-1]
        if date_from and date_to:
            ranges[voucher_type] = (date_from, date_to)
    return ranges


def save_vouchers_with_cursor(cursor: Any, result: dict[str, Any], timestamp: str = "") -> int:
    """Replace stored vouchers for each fetched type and date range. Caller commits.

    Run `cursor.execute(DDL)` before opening a transaction you care about: CREATE TABLE
    commits implicitly in MySQL.
    """
    timestamp = timestamp or str(result.get("fetchedAt") or datetime.now().isoformat(timespec="seconds"))
    details = result.get("voucherDetails") if isinstance(result.get("voucherDetails"), list) else []

    rows = []
    details_by_type: dict[str, list[str]] = {}
    for detail in details:
        if not isinstance(detail, dict):
            continue
        voucher_type = _audit_voucher_type(detail)
        if not voucher_type:
            continue
        voucher_date = to_iso_date(detail.get("date") or detail.get("voucherDate"))
        if voucher_date:
            details_by_type.setdefault(voucher_type, []).append(voucher_date)
        rows.append(
            (
                _row_id(voucher_type, detail, voucher_date),
                voucher_type,
                str(detail.get("voucherNumber") or "")[:255],
                voucher_date,
                str(detail.get("reference") or "")[:255],
                str(detail.get("party") or "")[:255],
                str(detail.get("narration") or ""),
                str(detail.get("masterId") or "")[:64],
                str(detail.get("guid") or "")[:255],
                str(detail.get("mrr") or "")[:100],
                _money(detail.get("amount")),
                timestamp,
                "Tally Audit Helper",
                timestamp,
            )
        )

    for voucher_type, (date_from, date_to) in _fetched_ranges(result, details_by_type).items():
        cursor.execute(
            "DELETE FROM `audit_tally_vouchers` WHERE `voucherType` = %s AND `voucherDate` BETWEEN %s AND %s",
            (voucher_type, date_from, date_to),
        )
    if rows:
        cursor.executemany(INSERT_SQL, rows)
    return len(rows)


def _load_env_file() -> None:
    base_dirs = [Path(sys.argv[0]).resolve().parent, Path(__file__).resolve().parent, Path.cwd()]
    for base in base_dirs:
        env_file = base / "tally_audit_dashboard_helper.env"
        if not env_file.exists():
            continue
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
        return


def _env(*keys: str) -> str:
    for key in keys:
        value = os.getenv(key)
        if value and value.strip():
            return value.strip()
    return ""


def save_tally_vouchers(result: dict[str, Any]) -> int:
    """Open a DB connection, save the vouchers in `result`, commit. Returns rows saved."""
    if pymysql is None:
        raise RuntimeError("PyMySQL is not installed. Run: pip install pymysql")
    _load_env_file()
    config = {
        "host": _env("LNPI_DB_HOST", "DB_HOST"),
        "user": _env("LNPI_DB_USER", "DB_USER"),
        "password": _env("LNPI_DB_PASSWORD", "DB_PASSWORD"),
        "database": _env("LNPI_DB_NAME", "DB_NAME"),
        "port": int(_env("LNPI_DB_PORT", "DB_PORT") or "3306"),
    }
    missing = [key for key in ("host", "user", "password", "database") if not config[key]]
    if missing:
        raise RuntimeError(f"DB settings missing for voucher sync: {', '.join(missing)}")

    connection = pymysql.connect(**config, autocommit=False)
    try:
        cursor = connection.cursor()
        cursor.execute(DDL)
        try:
            cursor.execute("ALTER TABLE `audit_tally_vouchers` ADD COLUMN `mrr` VARCHAR(100)")
        except Exception:
            pass  # column already exists
        saved = save_vouchers_with_cursor(cursor, result)
        connection.commit()
        cursor.close()
        LOGGER.info("Saved %s Tally voucher row(s) to audit_tally_vouchers", saved)
        return saved
    finally:
        connection.close()


def wrap_persist(persist_fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Wrap the helper's persist_audit_snapshot so vouchers are saved right after the snapshot."""

    def wrapped(date_from: str, date_to: str, values: dict[str, Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
        db_result = persist_fn(date_from, date_to, values, *args, **kwargs)
        db_result = dict(db_result or {})
        try:
            db_result["tallyVoucherRows"] = save_tally_vouchers(values)
        except Exception as error:  # never break the snapshot save
            LOGGER.exception("Saving Tally vouchers failed: %s", error)
            db_result["tallyVoucherRows"] = 0
            db_result["tallyVoucherError"] = str(error)
        return db_result

    return wrapped
