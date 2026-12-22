import argparse
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
import logging
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests

try:
    import pymysql
except ImportError:
    pymysql = None


def get_runtime_base_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS).resolve()
    return Path(__file__).resolve().parent


BASE_DIR = get_runtime_base_dir()
LOG_FILE = BASE_DIR / "tally_audit_dashboard_helper.log"
VOUCHER_LOG_FILE = BASE_DIR / "voucher_amount_log.log"
ENV_FILE = BASE_DIR / "tally_audit_dashboard_helper.env"


def setup_logger() -> logging.Logger:
    logger = logging.getLogger("tally_audit_dashboard_helper")
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")

    file_handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    logger.propagate = False
    return logger


def setup_voucher_logger() -> logging.Logger:
    logger = logging.getLogger("voucher_amount_log")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    VOUCHER_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s | %(message)s")

    file_handler = logging.FileHandler(VOUCHER_LOG_FILE, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    return logger


LOGGER = setup_logger()
VOUCHER_LOGGER = setup_voucher_logger()
def load_env_file(path: Path = ENV_FILE) -> None:
    if not path.exists():
        return

    for line_no, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            LOGGER.warning("Ignoring invalid env line %s in %s", line_no, path)
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            LOGGER.warning("Ignoring env line %s with empty key in %s", line_no, path)
            continue
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def first_env_value(*keys: str) -> str:
    for key in keys:
        value = os.getenv(key)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return ""


def parse_db_port(value: str) -> int:
    try:
        port = int(value or "3306")
    except ValueError:
        LOGGER.warning("Invalid DB port %s; using 3306", value)
        return 3306
    return port if 1 <= port <= 65535 else 3306


def parse_positive_int(value: str, default: int) -> int:
    try:
        parsed = int(value or "")
    except ValueError:
        return default
    return parsed if parsed > 0 else default


def get_db_config() -> tuple[Any, list[str]]:
    config = {
        "host": first_env_value("LNPI_DB_HOST", "DB_HOST"),
        "user": first_env_value("LNPI_DB_USER", "DB_USER"),
        "password": first_env_value("LNPI_DB_PASSWORD", "DB_PASSWORD"),
        "database": first_env_value("LNPI_DB_NAME", "DB_NAME"),
        "port": parse_db_port(first_env_value("LNPI_DB_PORT", "DB_PORT") or "3306"),
    }
    missing = []
    if not config["host"]:
        missing.append("LNPI_DB_HOST/DB_HOST")
    if not config["user"]:
        missing.append("LNPI_DB_USER/DB_USER")
    if not config["password"]:
        missing.append("LNPI_DB_PASSWORD/DB_PASSWORD")
    if not config["database"]:
        missing.append("LNPI_DB_NAME/DB_NAME")
    return (None, missing) if missing else (config, [])


def get_db_health() -> dict[str, Any]:
    config, missing = get_db_config()
    return {
        "dbConfigured": config is not None,
        "dbHost": config["host"] if config else first_env_value("LNPI_DB_HOST", "DB_HOST") or "",
        "dbName": config["database"] if config else first_env_value("LNPI_DB_NAME", "DB_NAME") or "",
        "dbPort": config["port"] if config else parse_db_port(first_env_value("LNPI_DB_PORT", "DB_PORT") or "3306"),
        "dbMissing": missing,
        "dbConfigFile": str(ENV_FILE),
        "dbDriverAvailable": pymysql is not None,
    }


def get_default_fetch_start_date(field: str | None = None) -> str:
    if field is not None and field in VOUCHER_TYPE_ENV_SUFFIX:
        suffix = VOUCHER_TYPE_ENV_SUFFIX[field]
        env_keys = (
            f"LNPI_AUDIT_DEFAULT_START_DATE_{suffix}",
            f"LNPI_AUDIT_HOSTINGER_FIRST_DATE_{suffix}",
            f"HOSTINGER_FIRST_DATE_{suffix}",
            "LNPI_AUDIT_DEFAULT_START_DATE",
            "LNPI_AUDIT_HOSTINGER_FIRST_DATE",
            "HOSTINGER_FIRST_DATE",
        )
    else:
        env_keys = (
            "LNPI_AUDIT_DEFAULT_START_DATE",
            "LNPI_AUDIT_HOSTINGER_FIRST_DATE",
            "HOSTINGER_FIRST_DATE",
        )

    date_from = first_env_value(*env_keys)
    if not date_from:
        return ""
    try:
        normalize_date_for_tally(date_from)
        return date_from
    except ValueError:
        LOGGER.warning(
            "Invalid default fetch start date %s for field %s. Expected YYYY-MM-DD or DD/MM/YYYY.",
            date_from,
            field or "shared",
        )
        return ""


def get_default_date_range() -> tuple[str, str]:
    return get_default_fetch_start_date(), datetime.now().strftime("%Y-%m-%d")


def iterate_date_chunks(start: datetime, end: datetime, chunk_days: int) -> list[tuple[datetime, datetime]]:
    if start > end:
        return []
    chunks = []
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=chunk_days - 1), end)
        chunks.append((cursor, chunk_end))
        cursor = chunk_end + timedelta(days=1)
    return chunks


def get_snapshot_id(date_from: str, date_to: str) -> str:
    return f"audit-{date_from or 'all'}-{date_to or 'all'}"


AUDIT_TALLY_VOUCHERS_DDL = """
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
      `amount` DECIMAL(15,2) NOT NULL DEFAULT 0,
      `fetchedAt` VARCHAR(50),
      `updatedBy` VARCHAR(255),
      `updateTimestamp` VARCHAR(255),
      KEY `idx_audit_tally_vouchers_type_date` (`voucherType`, `voucherDate`)
    )
"""


def to_iso_date(value: str) -> str:
    """YYYY-MM-DD for any date the helper accepts (YYYY-MM-DD, DD/MM/YYYY or Tally's YYYYMMDD)."""
    text = str(value or "").strip()
    if re.fullmatch(r"\d{8}", text):
        return format_tally_date(text)
    return format_tally_date(normalize_date_for_tally(text))


def get_tally_voucher_row_id(detail: dict[str, Any]) -> str:
    identity = detail.get("masterId") or detail.get("guid") or f"{detail.get('voucherNumber')}|{detail.get('date')}|{detail.get('amount')}"
    return hashlib.sha1(f"{detail.get('voucherType')}|{identity}".encode("utf-8")).hexdigest()


def persist_tally_vouchers(cursor: Any, values: dict[str, Any], timestamp: str) -> int:
    """Replace the stored vouchers for every voucher type and date range that was just fetched.

    Deleting by type + range first means a voucher deleted or cancelled in Tally also
    disappears from the dashboard on the next fetch.
    """
    voucher_ranges = values.get("voucherRanges") if isinstance(values.get("voucherRanges"), dict) else {}
    details = values.get("voucherDetails") if isinstance(values.get("voucherDetails"), list) else []

    for field, voucher_type in VOUCHER_TYPES.items():
        voucher_range = voucher_ranges.get(field) or {}
        if not voucher_range.get("dateFrom") or not voucher_range.get("dateTo"):
            continue
        cursor.execute(
            "DELETE FROM `audit_tally_vouchers` WHERE `voucherType` = %s AND `voucherDate` BETWEEN %s AND %s",
            (voucher_type, to_iso_date(voucher_range["dateFrom"]), to_iso_date(voucher_range["dateTo"])),
        )

    rows = []
    for detail in details:
        voucher_type = str(detail.get("voucherType") or "")
        if voucher_type not in FIELD_BY_VOUCHER_TYPE:
            continue
        rows.append(
            (
                get_tally_voucher_row_id(detail),
                voucher_type,
                str(detail.get("voucherNumber") or "")[:255],
                str(detail.get("date") or ""),
                str(detail.get("reference") or "")[:255],
                str(detail.get("party") or "")[:255],
                str(detail.get("narration") or ""),
                str(detail.get("masterId") or "")[:64],
                str(detail.get("guid") or "")[:255],
                round_money(float(detail.get("amount") or 0)),
                timestamp,
                "Tally Audit Helper",
                timestamp,
            )
        )
    if rows:
        cursor.executemany(
            """
            INSERT INTO `audit_tally_vouchers`
              (id, voucherType, voucherNumber, voucherDate, reference, party, narration, masterId, guid, amount, fetchedAt, updatedBy, updateTimestamp)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
              voucherType = VALUES(voucherType), voucherNumber = VALUES(voucherNumber), voucherDate = VALUES(voucherDate),
              reference = VALUES(reference), party = VALUES(party), narration = VALUES(narration),
              masterId = VALUES(masterId), guid = VALUES(guid), amount = VALUES(amount),
              fetchedAt = VALUES(fetchedAt), updatedBy = VALUES(updatedBy), updateTimestamp = VALUES(updateTimestamp)
            """,
            rows,
        )
    return len(rows)


def persist_audit_snapshot(date_from: str, date_to: str, values: dict[str, Any]) -> dict[str, Any]:
    snapshot_id = get_snapshot_id(date_from, date_to)
    config, missing = get_db_config()
    if missing:
        LOGGER.warning("Skipping DB persistence for %s because DB config is missing: %s", snapshot_id, ", ".join(missing))
        return {"dbPersisted": False, "snapshotId": snapshot_id, "dbMissing": missing}
    if pymysql is None:
        LOGGER.warning("Skipping DB persistence for %s because PyMySQL is not installed", snapshot_id)
        return {"dbPersisted": False, "snapshotId": snapshot_id, "dbMissing": ["PyMySQL"]}

    counts = values.get("counts") if isinstance(values.get("counts"), dict) else {}
    invoice_count = int(counts.get("Purchase") or 0)
    consumption_count = int(counts.get("Consumption Journal") or 0)
    manufacturing_count = int(counts.get("Manufacturing Journal") or 0)
    sale_count = int(counts.get("Sales") or 0)
    debit_note_count = int(counts.get("Debit Note") or 0)

    timestamp = str(values.get("fetchedAt") or datetime.now().isoformat(timespec="seconds"))
    params = (
        snapshot_id,
        date_from,
        date_to,
        round_money(float(values.get("invoiceValueTally") or 0)),
        round_money(float(values.get("consumptionValueTally") or 0)),
        round_money(float(values.get("manufacturingValueTally") or 0)),
        round_money(float(values.get("saleValueTally") or 0)),
        round_money(float(values.get("debitNoteTally") or 0)),
        invoice_count,
        consumption_count,
        manufacturing_count,
        sale_count,
        debit_note_count,
        "Tally Audit Helper",
        timestamp,
    )
    sql = """
        INSERT INTO audit_dashboard_snapshots
          (id, dateFrom, dateTo, invoiceValueTally, consumptionValueTally, manufacturingValueTally, saleValueTally, debitNoteTally,
           invoiceCountTally, consumptionCountTally, manufacturingCountTally, saleCountTally, debitNoteCountTally,
           updatedBy, updateTimestamp)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE
          dateFrom = VALUES(dateFrom),
          dateTo = VALUES(dateTo),
          invoiceValueTally = VALUES(invoiceValueTally),
          consumptionValueTally = VALUES(consumptionValueTally),
          manufacturingValueTally = VALUES(manufacturingValueTally),
          saleValueTally = VALUES(saleValueTally),
          debitNoteTally = VALUES(debitNoteTally),
          invoiceCountTally = VALUES(invoiceCountTally),
          consumptionCountTally = VALUES(consumptionCountTally),
          manufacturingCountTally = VALUES(manufacturingCountTally),
          saleCountTally = VALUES(saleCountTally),
          debitNoteCountTally = VALUES(debitNoteCountTally),
          updatedBy = VALUES(updatedBy),
          updateTimestamp = VALUES(updateTimestamp)
    """

    connection = None
    try:
        safe_config = {key: value for key, value in config.items() if key != "password"}
        LOGGER.info("Persisting audit snapshot %s to MySQL %s", snapshot_id, safe_config)
        connection = pymysql.connect(
            host=config["host"],
            port=config["port"],
            user=config["user"],
            password=config["password"],
            database=config["database"],
            autocommit=False,
        )
        cursor = connection.cursor()
        # DDL commits implicitly in MySQL, so run it before the snapshot/voucher writes.
        cursor.execute(AUDIT_TALLY_VOUCHERS_DDL)
        cursor.execute(sql, params)
        voucher_rows = persist_tally_vouchers(cursor, values, timestamp)
        connection.commit()
        cursor.close()
        LOGGER.info("Audit snapshot %s persisted successfully with %s Tally voucher row(s)", snapshot_id, voucher_rows)
        return {"dbPersisted": True, "snapshotId": snapshot_id, "tallyVoucherRows": voucher_rows}
    except Exception as error:
        LOGGER.exception("Failed to persist audit snapshot %s: %s", snapshot_id, error)
        return {"dbPersisted": False, "snapshotId": snapshot_id, "dbError": str(error)}
    finally:
        if connection is not None:
            connection.close()


load_env_file()

HELPER_HOST = os.getenv("LNPI_AUDIT_HELPER_HOST", "127.0.0.1")
HELPER_PORT = int(os.getenv("LNPI_AUDIT_HELPER_PORT", "8765"))
CONNECT_TIMEOUT = float(os.getenv("LNPI_AUDIT_CONNECT_TIMEOUT", "1.5"))
REQUEST_TIMEOUT = float(os.getenv("LNPI_AUDIT_TALLY_TIMEOUT", "60"))
MAX_REQUEST_BYTES = int(os.getenv("LNPI_AUDIT_MAX_REQUEST_BYTES", "4096"))
CHUNK_SIZE_DAYS = parse_positive_int(os.getenv("LNPI_AUDIT_CHUNK_DAYS", "10"), 10)
SLOW_CHUNK_THRESHOLD_SECONDS = parse_positive_int(os.getenv("LNPI_AUDIT_SLOW_CHUNK_THRESHOLD_SECONDS", "60"), 60)

AUTO_FETCH_ON_START = str(
    first_env_value("LNPI_AUDIT_AUTO_FETCH_ON_START", "LNPI_AUDIT_AUTO_FETCH_ON_STARTUP") or "false"
).strip().lower() in {"1", "true", "yes", "on"}
EXIT_AFTER_AUTO_FETCH = str(os.getenv("LNPI_AUDIT_EXIT_AFTER_AUTO_FETCH", "true")).strip().lower() in {"1", "true", "yes", "on"}

# Dashboard field -> Tally voucher type name. Each type is fetched in parallel.
VOUCHER_TYPES = {
    "invoiceValueTally": "Purchase",
    "consumptionValueTally": "Consumption Journal",
    "manufacturingValueTally": "Manufacturing Journal",
    "saleValueTally": "Sales",
    "debitNoteTally": "Debit Note",
}
# Tally voucher type name -> dashboard field (used by the voucher-list endpoint).
FIELD_BY_VOUCHER_TYPE = {voucher_type: field for field, voucher_type in VOUCHER_TYPES.items()}

VOUCHER_TYPE_ENV_SUFFIX = {
    "invoiceValueTally": "PURCHASE",
    "consumptionValueTally": "CONSUMPTION_JOURNAL",
    "manufacturingValueTally": "MANUFACTURING_JOURNAL",
    "saleValueTally": "SALES",
    "debitNoteTally": "DEBIT_NOTE",
}

ALLOWED_ORIGIN_PATTERNS = (
    re.compile(r"^https://[a-z0-9-]+\.hostingersite\.com$", re.IGNORECASE),
    re.compile(r"^https://[a-z0-9-]+\.hostinger\.com$", re.IGNORECASE),
    re.compile(r"^http://localhost:\d+$", re.IGNORECASE),
    re.compile(r"^http://127\.0\.0\.1:\d+$", re.IGNORECASE),
)


def parse_csv_values(value: str, fallback: list[str]) -> list[str]:
    values = [entry.strip() for entry in str(value or "").split(",") if entry.strip()]
    return values or fallback


def parse_tally_ports() -> list[int]:
    raw_ports = parse_csv_values(os.getenv("LNPI_AUDIT_TALLY_PORTS", ""), ["9004"])
    ports = []
    for raw_port in raw_ports:
        try:
            port = int(raw_port)
        except ValueError:
            LOGGER.warning("Ignoring invalid Tally port value: %s", raw_port)
            continue
        if 1 <= port <= 65535:
            ports.append(port)
        else:
            LOGGER.warning("Ignoring out-of-range Tally port value: %s", raw_port)
    return ports or [9004]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="LNPI Tally audit helper")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Fetch data once and exit instead of running as an HTTP server. "
        "If dates are omitted, uses LNPI_AUDIT_DEFAULT_START_DATE to today.",
    )
    parser.add_argument("--date-from", default="", help="Date range start in YYYY-MM-DD format")
    parser.add_argument("--date-to", default="", help="Date range end in YYYY-MM-DD format")
    return parser.parse_args(argv)


def run_once(date_from: str, date_to: str) -> None:
    if not date_from or not date_to:
        default_from, default_to = get_default_date_range()
        if default_from:
            date_from = date_from or default_from
            date_to = date_to or default_to
        else:
            raise ValueError("Both --date-from and --date-to are required, or set LNPI_AUDIT_DEFAULT_START_DATE.")

    voucher_ranges = {field: (date_from, date_to) for field in VOUCHER_TYPES}
    LOGGER.info("One-shot fetch requested for %s to %s", date_from, date_to)
    result = fetch_tally_values(voucher_ranges)
    snapshot_from = min(from_date for from_date, _ in voucher_ranges.values())
    snapshot_to = max(to_date for _, to_date in voucher_ranges.values())
    db_result = persist_audit_snapshot(snapshot_from, snapshot_to, result)
    payload = {"ok": True, **result, **db_result}
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def auto_fetch_default_date_range() -> bool:
    default_from, default_to = get_default_date_range()
    if not default_to:
        LOGGER.info("No default end date configured; skipping auto-fetch before server start.")
        return False

    voucher_ranges = {
        field: (get_default_fetch_start_date(field) or default_from, default_to)
        for field in VOUCHER_TYPES
    }

    if any(not from_date for from_date, _ in voucher_ranges.values()):
        LOGGER.info("No default start date configured for all voucher types; skipping auto-fetch before server start.")
        return False

    LOGGER.info("Auto-fetching default voucher-specific ranges before server start: %s", voucher_ranges)
    try:
        result = fetch_tally_values(voucher_ranges)
        snapshot_from = min(from_date for from_date, _ in voucher_ranges.values())
        snapshot_to = max(to_date for _, to_date in voucher_ranges.values())
        db_result = persist_audit_snapshot(snapshot_from, snapshot_to, result)
        payload = {"ok": True, **result, **db_result}
        LOGGER.info("Auto-fetch completed successfully: %s", json.dumps(payload, ensure_ascii=False))
        return True
    except Exception as error:
        LOGGER.exception("Auto-fetch for default date range failed: %s", error)
        return False


def build_tally_url_candidates() -> list[str]:
    hosts = parse_csv_values(os.getenv("LNPI_AUDIT_TALLY_HOSTS", ""), ["localhost"])
    return [f"http://{host}:{port}" for port in parse_tally_ports() for host in hosts]


def escape_xml(value: Any) -> str:
    return (
        str(value or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


# Tally sometimes emits control characters (raw or as character references) that are invalid in XML 1.0.
def clean_tally_xml(xml_text: str) -> str:
    cleaned = str(xml_text or "")
    cleaned = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", cleaned)
    cleaned = re.sub(r"&#(?:0?[0-8]|1[12]|1[4-9]|2[0-9]|3[01]);", "", cleaned)
    cleaned = re.sub(r"&#x(?:[0-8]|[bBcCeE]|1[0-9A-Fa-f]);", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def normalize_date_for_tally(value: str) -> str:
    text = str(value or "").strip()[:10]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y%m%d")
        except ValueError:
            continue
    raise ValueError(f"Invalid date '{value}'. Expected YYYY-MM-DD.")


def format_tally_date(value: str) -> str:
    """Convert Tally's YYYYMMDD to YYYY-MM-DD for the dashboard; other formats pass through."""
    text = str(value or "").strip()
    if re.fullmatch(r"\d{8}", text):
        return f"{text[0:4]}-{text[4:6]}-{text[6:8]}"
    return text


def validate_date_range(date_from: str, date_to: str) -> tuple[str, str]:
    tally_from = normalize_date_for_tally(date_from)
    tally_to = normalize_date_for_tally(date_to)
    if tally_from > tally_to:
        raise ValueError("dateFrom cannot be after dateTo.")
    return tally_from, tally_to


def parse_amount(value: Any) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    text = text.replace(",", "")
    negative = text.startswith("-") or text.endswith("Cr")
    cleaned = re.sub(r"[^0-9.\-]", "", text)
    try:
        amount = float(cleaned or 0)
    except ValueError:
        return 0.0
    return -abs(amount) if negative else amount


def round_money(value: float) -> float:
    return round(float(value or 0), 2)


def build_voucher_collection_xml(voucher_type: str, date_from: str, date_to: str) -> str:
    safe_type = escape_xml(voucher_type)
    return f"""
<ENVELOPE>
  <HEADER>
    <TALLYREQUEST>Export Data</TALLYREQUEST>
  </HEADER>
  <BODY>
    <EXPORTDATA>
      <REQUESTDESC>
        <REPORTNAME>Voucher Register</REPORTNAME>
        <STATICVARIABLES>
          <SVFROMDATE>{date_from}</SVFROMDATE>
          <SVTODATE>{date_to}</SVTODATE>
          <VOUCHERTYPENAME>{safe_type}</VOUCHERTYPENAME>
          <EXPLODEFLAG>Yes</EXPLODEFLAG>
          <SHOWINVENTORYDETAILS>Yes</SHOWINVENTORYDETAILS>
          <SHOWSTOCKITEMDETAILS>Yes</SHOWSTOCKITEMDETAILS>
          <SHOWVALUES>Yes</SHOWVALUES>
          <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
        </STATICVARIABLES>
      </REQUESTDESC>
    </EXPORTDATA>
  </BODY>
</ENVELOPE>
"""


def post_xml_to_url(session: requests.Session, url: str, payload: str) -> str:
    response = session.post(
        url,
        data=payload.encode("utf-8"),
        headers={"Content-Type": "application/xml", "User-Agent": "LNPIAuditTallyHelper/1.1"},
        timeout=(CONNECT_TIMEOUT, REQUEST_TIMEOUT),
    )
    response.raise_for_status()
    return response.text

def log_fetch_issue(url: str, error: Exception, stage: str) -> None:
    LOGGER.error("Tally fetch issue at %s during %s: %s", url, stage, error, exc_info=True)


def is_truthy_tally_flag(value: str) -> bool:
    return str(value or "").strip().lower() in {"yes", "true", "1"}


def child_text(element: ET.Element, names: tuple[str, ...]) -> str:
    wanted = {name.upper() for name in names}
    for child in list(element):
        tag = child.tag.split("}", 1)[-1].upper()
        if tag in wanted:
            return str(child.text or "").strip()
    return ""


def tally_response_error(xml_text: str) -> str:
    cleaned = clean_tally_xml(xml_text)
    if not cleaned:
        return ""
    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError:
        return ""
    for node in root.iter():
        tag = node.tag.split("}", 1)[-1].upper()
        if tag in {"LINEERROR", "ERROR", "ERRORMSG"} and str(node.text or "").strip():
            return str(node.text or "").strip()
    return ""


def find_voucher_field(voucher: ET.Element, tags: tuple[str, ...]) -> str:
    wanted = {tag.upper() for tag in tags}
    for child in list(voucher):
        tag = child.tag.split("}", 1)[-1].upper()
        if tag in wanted and child.text:
            return str(child.text).strip()
    for node in voucher.iter():
        tag = node.tag.split("}", 1)[-1].upper()
        if tag in wanted and node.text:
            return str(node.text).strip()
    return ""


def extract_mrr_from_voucher(voucher: ET.Element) -> str:
    """Try to extract an MRR identifier from the voucher narration or related fields.

    Returns the matched MRR string (e.g. 'MI/26-27/00008') or empty string if not found.
    """
    text = find_voucher_field(voucher, ("NARRATION", "MEMO", "REMARKS"))
    if not text:
        return ""
    # Prefer an explicit "MRR No: MI/yy-yy/nnn" mention.
    m = re.search(
        r"\bMRR\b\s*(?:No\b\s*[:\-]?\s*)?(MI/\d{2}-\d{2}/\d+)\b",
        text,
        flags=re.IGNORECASE,
    )
    if m:
        return m.group(1).strip()
    # Fall back to any bare MI/yy-yy/nnn identifier.
    m2 = re.search(r"\b(MI/\d{2}-\d{2}/\d+)\b", text, flags=re.IGNORECASE)
    if m2:
        return m2.group(1).strip()
    return ""


def extract_voucher_amount_fields(voucher: ET.Element) -> dict[str, str]:
    before_gst = find_voucher_field(voucher, ("BASICAMOUNT", "GROSSAMOUNT", "ITEMAMOUNT", "AMOUNTBEFORETAX", "AMOUNT", "VOUCHERAMOUNT"))
    after_gst = find_voucher_field(voucher, ("NETAMOUNT", "VOUCHERTOTAL", "VOUCHERAMOUNT", "AMOUNTAFTERTAX", "AMOUNT"))
    round_off = find_voucher_field(voucher, ("ROUNDINGAMOUNT", "ROUNDOFF", "ROUNDOFFAMOUNT"))
    other_charges = find_voucher_field(voucher, ("OTHERCHARGES", "ADDITIONALEXPENSE", "ADDLEXPENSE", "CHARGES", "TAXAMOUNT", "CGSTAMOUNT", "SGSTAMOUNT", "IGSTAMOUNT"))

    if not before_gst and after_gst and round_off:
        try:
            before = parse_amount(after_gst) - parse_amount(round_off)
            before_gst = str(round_money(before))
        except Exception:
            pass

    return {
        "beforeGST": before_gst,
        "afterGST": after_gst,
        "roundOff": round_off,
        "otherCharges": other_charges,
    }


def log_voucher_amount(voucher: ET.Element, amount: float) -> None:
    voucher_number = child_text(voucher, ("VOUCHERNUMBER", "VOUCHERNUM", "VOUCHERNO"))
    voucher_date = child_text(voucher, ("DATE",))
    voucher_type = child_text(voucher, ("VOUCHERTYPENAME", "VOUCHERTYPE"))
    fields = extract_voucher_amount_fields(voucher)
    if voucher_type == "Consumption Journal":
        fields = {
            "beforeGST": "<not-applicable>",
            "afterGST": "<not-applicable>",
            "roundOff": "<not-applicable>",
            "otherCharges": "<not-applicable>",
        }
    mrr = extract_mrr_from_voucher(voucher)
    VOUCHER_LOGGER.info(
        "voucher=%s | date=%s | type=%s | beforeGST=%s | afterGST=%s | roundOff=%s | otherCharges=%s | mrr=%s | amount=%s",
        voucher_number or "<unknown>",
        voucher_date or "<unknown>",
        voucher_type or "<unknown>",
        fields["beforeGST"] or "<missing>",
        fields["afterGST"] or "<missing>",
        fields["roundOff"] or "<missing>",
        fields["otherCharges"] or "<missing>",
        mrr or "<none>",
        round_money(amount),
    )



def local_tag(element: ET.Element) -> str:
    return element.tag.split("}", 1)[-1].upper()


def direct_child_text(element: ET.Element, name: str) -> str:
    wanted = name.upper()
    for child in list(element):
        if local_tag(child) == wanted:
            return str(child.text or "").strip()
    return ""


def get_stock_journal_line_amount_total(
    voucher: ET.Element,
    *,
    outward_only: bool = False,
    calculate_from_qty_rate: bool = False,
) -> float:
    line_amounts = []
    for node in voucher.iter():
        node_tag = local_tag(node)
        child_tags = {local_tag(child) for child in list(node)}
        if not child_tags.intersection({"STOCKITEMNAME", "ACTUALQTY", "BILLEDQTY", "RATE", "AMOUNT"}):
            continue
        is_outward_entry = node_tag.endswith("INVENTORYENTRIESOUT.LIST")
        is_all_inventory_entry = node_tag.endswith("ALLINVENTORYENTRIES.LIST")
        if outward_only and not is_outward_entry:
            continue
        if not outward_only and not is_outward_entry and not is_all_inventory_entry:
            continue

        qty = parse_amount(direct_child_text(node, "ACTUALQTY") or direct_child_text(node, "BILLEDQTY"))
        rate = parse_amount(direct_child_text(node, "RATE"))
        amount = qty * rate
        if not calculate_from_qty_rate and amount == 0.0:
            amount = parse_amount(direct_child_text(node, "AMOUNT"))

        if amount != 0.0:
            line_amounts.append(abs(amount))

    return round_money(sum(line_amounts)) if line_amounts else 0.0


def get_voucher_amount(voucher: ET.Element, fallback_voucher_type: str = "") -> float:
    voucher_type = child_text(voucher, ("VOUCHERTYPENAME", "VOUCHERTYPE")) or fallback_voucher_type
    if voucher_type == "Consumption Journal":
        amount = get_stock_journal_line_amount_total(
            voucher,
            outward_only=True,
            calculate_from_qty_rate=True,
        )
        log_voucher_amount(voucher, amount)
        return amount

    preferred_tags = ("LNPIVOUCHERAMOUNT", "VOUCHERAMOUNT", "VOUCHERTOTAL", "NETAMOUNT")
    raw_amount = child_text(voucher, preferred_tags + ("AMOUNT",))
    candidates = []
    for node in voucher.iter():
        tag = local_tag(node)
        if tag in set(preferred_tags) | {"AMOUNT"} and node.text:
            value = str(node.text).strip()
            candidates.append((tag, value))

    if not raw_amount and candidates:
        for preferred_tag in preferred_tags:
            for tag, value in candidates:
                if tag == preferred_tag:
                    raw_amount = value
                    break
            if raw_amount:
                break
        if not raw_amount:
            best = max(candidates, key=lambda pair: abs(parse_amount(pair[1])))
            raw_amount = best[1]

    amount = abs(parse_amount(raw_amount))
    if amount == 0.0 and voucher_type == "Manufacturing Journal":
        amount = get_stock_journal_line_amount_total(voucher)

    if amount == 0.0 and candidates:
        VOUCHER_LOGGER.info(
            "voucher=%s | candidateAmounts=%s",
            child_text(voucher, ("VOUCHERNUMBER", "VOUCHERNUM", "VOUCHERNO")) or "<unknown>",
            ", ".join(f"{tag}={value}" for tag, value in candidates),
        )

    log_voucher_amount(voucher, amount)
    return amount


def build_voucher_detail(voucher: ET.Element, amount: float, fallback_voucher_type: str = "") -> dict[str, Any]:
    """One row per voucher for the Audit Dashboard side-by-side compare."""
    raw_date = child_text(voucher, ("DATE",))
    tally_voucher_type = (
        child_text(voucher, ("VOUCHERTYPENAME", "VOUCHERTYPE")) or str(voucher.get("VCHTYPE") or "") or fallback_voucher_type
    )
    return {
        "voucherNumber": child_text(voucher, ("VOUCHERNUMBER", "VOUCHERNUM", "VOUCHERNO")) or str(voucher.get("VOUCHERNUMBER") or ""),
        "voucherDate": raw_date,
        "date": format_tally_date(raw_date),
        # The type that was requested (Purchase, Sales, ...), so sub-types such as "Purchase GST"
        # stay grouped with the dashboard row whose total they are part of.
        "voucherType": fallback_voucher_type or tally_voucher_type,
        "tallyVoucherType": tally_voucher_type,
        "reference": child_text(voucher, ("REFERENCE",)),
        "party": child_text(voucher, ("PARTYLEDGERNAME", "PARTYNAME")),
        "narration": child_text(voucher, ("NARRATION",)),
        "masterId": child_text(voucher, ("MASTERID",)),
        "guid": child_text(voucher, ("GUID",)),
        "amount": round_money(amount),
        "mrr": extract_mrr_from_voucher(voucher),
    }


def parse_voucher_total(xml_text: str, voucher_type: str = "") -> tuple[float, int, list[dict[str, Any]]]:
    cleaned = clean_tally_xml(xml_text)
    if not cleaned:
        return 0.0, 0, []
    tally_error = tally_response_error(cleaned)
    if tally_error:
        raise ValueError(f"Tally returned an error: {tally_error}")
    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError as error:
        preview = re.sub(r"\s+", " ", cleaned[:300]).strip()
        raise ValueError(f"Unable to parse Tally XML response: {error}. Response preview: {preview}") from error

    total = 0.0
    count = 0
    details = []
    for voucher in root.iter():
        tag = voucher.tag.split("}", 1)[-1].upper()
        if tag != "VOUCHER":
            continue
        if is_truthy_tally_flag(child_text(voucher, ("ISCANCELLED", "CANCELLED"))):
            continue
        if is_truthy_tally_flag(child_text(voucher, ("ISOPTIONAL", "OPTIONAL"))):
            continue
        amount = get_voucher_amount(voucher, voucher_type)
        total += amount
        count += 1
        details.append(build_voucher_detail(voucher, amount, voucher_type))
    return round_money(total), count, details


def fetch_one_voucher_type(url: str, field: str, voucher_type: str, date_from: str, date_to: str) -> tuple[str, str, float, int, list[dict[str, Any]]]:
    xml_text = build_voucher_collection_xml(voucher_type, date_from, date_to)
    LOGGER.info("Starting Tally fetch for %s from %s (%s to %s)", voucher_type, url, date_from, date_to)
    start_time = datetime.now()
    try:
        with requests.Session() as session:
            response_text = post_xml_to_url(session, url, xml_text)
        elapsed = (datetime.now() - start_time).total_seconds()
        total, count, details = parse_voucher_total(response_text, voucher_type)
        LOGGER.info(
            "Completed Tally fetch for %s from %s in %.2f seconds: total=%.2f count=%s",
            voucher_type,
            url,
            elapsed,
            total,
            count,
        )
        return field, voucher_type, total, count, details
    except Exception as error:
        elapsed = (datetime.now() - start_time).total_seconds()
        LOGGER.exception(
            "Tally fetch failed for %s from %s after %.2f seconds: %s",
            voucher_type,
            url,
            elapsed,
            error,
        )
        raise


def _fetch_voucher_type_range(
    url: str,
    field: str,
    voucher_type: str,
    date_from: str,
    date_to: str,
) -> tuple[str, str, float, int, list[dict[str, Any]], float]:
    tally_from, tally_to = validate_date_range(date_from, date_to)
    try:
        start_date = datetime.strptime(tally_from, "%Y%m%d")
        end_date = datetime.strptime(tally_to, "%Y%m%d")
    except ValueError as error:
        raise ValueError(f"Invalid voucher range for {voucher_type}: {date_from} to {date_to}") from error

    chunk_ranges = iterate_date_chunks(start_date, end_date, CHUNK_SIZE_DAYS)
    total = 0.0
    count = 0
    details = []
    total_elapsed = 0.0

    LOGGER.info(
        "Fetching %s for %s to %s in %s chunk(s)",
        voucher_type,
        tally_from,
        tally_to,
        len(chunk_ranges),
    )

    for index, (chunk_start, chunk_end) in enumerate(chunk_ranges, start=1):
        chunk_from = chunk_start.strftime("%Y%m%d")
        chunk_to = chunk_end.strftime("%Y%m%d")
        LOGGER.info(
            "Starting %s chunk %s/%s for %s to %s",
            voucher_type,
            index,
            len(chunk_ranges),
            chunk_from,
            chunk_to,
        )
        request_start_time = datetime.now()
        _, _, chunk_total, chunk_count, chunk_details = fetch_one_voucher_type(
            url,
            field,
            voucher_type,
            chunk_from,
            chunk_to,
        )
        LOGGER.info(
            "Completed %s chunk %s/%s from %s: %.2f across %s voucher(s)",
            voucher_type,
            index,
            len(chunk_ranges),
            url,
            chunk_total,
            chunk_count,
        )
        total += chunk_total
        count += chunk_count
        details.extend(chunk_details)
        total_elapsed += (datetime.now() - request_start_time).total_seconds()

    LOGGER.info(
        "Completed fetch for %s from %s in %.2f seconds", voucher_type, url, total_elapsed
    )
    return field, voucher_type, total, count, details, total_elapsed


def fetch_tally_values(voucher_ranges: dict[str, tuple[str, str]]) -> dict[str, Any]:
    missing_ranges = [field for field in VOUCHER_TYPES if field not in voucher_ranges]
    if missing_ranges:
        raise ValueError(f"Missing voucher ranges for: {', '.join(missing_ranges)}")

    last_errors = []
    tally_url_candidates = build_tally_url_candidates()
    LOGGER.info("Fetch requested for voucher ranges %s", voucher_ranges)

    for url in tally_url_candidates:
        try:
            LOGGER.info("Trying Tally XML URL %s", url)
            values = {}
            counts = {}
            all_voucher_details = []
            total_elapsed = 0.0

            with ThreadPoolExecutor(max_workers=len(VOUCHER_TYPES)) as executor:
                futures = {
                    executor.submit(
                        _fetch_voucher_type_range,
                        url,
                        field,
                        voucher_type,
                        *voucher_ranges[field],
                    ): field
                    for field, voucher_type in VOUCHER_TYPES.items()
                }

                for future in as_completed(futures):
                    field, voucher_type, total, count, details, elapsed = future.result()
                    values[field] = total
                    counts[voucher_type] = count
                    all_voucher_details.extend(details)
                    total_elapsed += elapsed

            LOGGER.info("Tally fetch from %s completed in %.2f seconds", url, total_elapsed)
            LOGGER.info("Tally fetch succeeded from %s", url)
            return {
                **values,
                "voucherRanges": {
                    field: {"dateFrom": from_date, "dateTo": to_date}
                    for field, (from_date, to_date) in voucher_ranges.items()
                },
                "sourceUrl": url,
                "fetchedAt": datetime.now().isoformat(timespec="seconds"),
                "counts": counts,
                "voucherDetails": all_voucher_details,
                "fetchDurationSeconds": round_money(total_elapsed),
                "chunkSizeDays": CHUNK_SIZE_DAYS,
                "slowChunkThresholdSeconds": SLOW_CHUNK_THRESHOLD_SECONDS,
            }
        except Exception as error:
            LOGGER.warning("Tally XML URL %s failed: %s", url, error)
            last_errors.append(f"{url}: {error}")

    ports = ", ".join(str(port) for port in parse_tally_ports())
    LOGGER.error("No Tally XML/HTTP endpoint responded. Last errors: %s", " | ".join(last_errors[-4:]))
    raise RuntimeError(
        f"No Tally XML/HTTP endpoint responded on configured ports ({ports}). "
        + " | ".join(last_errors[-4:])
    )


def fetch_tally_voucher_list(voucher_type: str, date_from: str, date_to: str) -> dict[str, Any]:
    """List every voucher of one type, for the Audit Dashboard voucher compare.

    Uses the same chunked fetch and amount logic as fetch_tally_values, so the list
    adds up to the Tally Value shown in the Value Match table. Nothing is written to the DB.
    """
    field = FIELD_BY_VOUCHER_TYPE.get(voucher_type)
    if not field:
        raise ValueError(f"Unsupported voucherType '{voucher_type}'. Allowed: {', '.join(VOUCHER_TYPES.values())}")
    validate_date_range(date_from, date_to)

    last_errors = []
    for url in build_tally_url_candidates():
        try:
            _, _, total, count, details, elapsed = _fetch_voucher_type_range(url, field, voucher_type, date_from, date_to)
            LOGGER.info("Voucher list for %s from %s: %s voucher(s), total=%.2f", voucher_type, url, count, total)
            return {
                "voucherType": voucher_type,
                "dateFrom": date_from,
                "dateTo": date_to,
                "sourceUrl": url,
                "fetchedAt": datetime.now().isoformat(timespec="seconds"),
                "total": round_money(total),
                "count": count,
                "fetchDurationSeconds": round_money(elapsed),
                "vouchers": details,
            }
        except Exception as error:
            LOGGER.warning("Voucher list from %s failed: %s", url, error)
            last_errors.append(f"{url}: {error}")

    ports = ", ".join(str(port) for port in parse_tally_ports())
    raise RuntimeError(
        f"No Tally XML/HTTP endpoint responded on configured ports ({ports}). "
        + " | ".join(last_errors[-4:])
    )



def read_json_request(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    raw_length = handler.headers.get("Content-Length", "0") or "0"
    try:
        length = int(raw_length)
    except ValueError as error:
        raise ValueError("Invalid Content-Length header.") from error
    if length > MAX_REQUEST_BYTES:
        raise ValueError(f"Request body too large. Limit is {MAX_REQUEST_BYTES} bytes.")
    body = handler.rfile.read(length).decode("utf-8") if length else "{}"
    try:
        data = json.loads(body or "{}")
    except json.JSONDecodeError as error:
        raise ValueError(f"Invalid JSON body: {error.msg}") from error
    if not isinstance(data, dict):
        raise ValueError("JSON body must be an object.")
    return data


def normalize_request_date(value: str) -> str:
    text = str(value or "").strip().lower()
    if text in {"", "auto", "default"}:
        return ""
    if text == "today":
        return datetime.now().strftime("%Y-%m-%d")
    if text == "first":
        return "first"
    return value


def _normalize_voucher_request_date(value: Any) -> str:
    return normalize_request_date(str(value or ""))


def _resolve_request_date(value: str, default_from: str, default_to: str) -> str:
    if value == "first":
        return default_from
    if value == "today":
        return default_to
    return value or ""


def _get_voucher_date_value(data: dict[str, Any], field: str, direction: str) -> str:
    key = f"{field}{direction}"
    return _normalize_voucher_request_date(data.get(key, ""))


def _get_voucher_range_from_object(range_obj: Any, field: str) -> tuple[str, str]:
    if not isinstance(range_obj, dict):
        return "", ""
    return (
        _normalize_voucher_request_date(range_obj.get("dateFrom", "")),
        _normalize_voucher_request_date(range_obj.get("dateTo", "")),
    )


def _get_voucher_date_from_keys(data: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = _normalize_voucher_request_date(data.get(key, ""))
        if value:
            return value
    return ""


def get_request_voucher_ranges(data: dict[str, Any]) -> dict[str, tuple[str, str]]:
    default_from, default_to = get_default_date_range()
    common_from = _normalize_voucher_request_date(data.get("dateFrom", ""))
    common_to = _normalize_voucher_request_date(data.get("dateTo", ""))

    if common_from == "first":
        common_from = default_from
    if common_to == "today":
        common_to = default_to

    if not common_from:
        common_from = default_from
    if not common_to:
        common_to = default_to

    if not common_from or not common_to:
        raise ValueError("dateFrom and dateTo are required.")

    date_ranges = data.get("dateRanges")
    voucher_ranges = {}

    for field, voucher_type in VOUCHER_TYPES.items():
        field_from, field_to = "", ""

        if isinstance(date_ranges, dict):
            for range_key in (field, voucher_type):
                range_obj = date_ranges.get(range_key)
                if not isinstance(range_obj, dict):
                    continue
                field_from, field_to = (
                    _normalize_voucher_request_date(range_obj.get("dateFrom", "")),
                    _normalize_voucher_request_date(range_obj.get("dateTo", "")),
                )
                if field_from or field_to:
                    break

        if not field_from:
            field_from = _get_voucher_date_from_keys(
                data,
                (f"{voucher_type}DateFrom", f"{field}DateFrom"),
            )
        if not field_to:
            field_to = _get_voucher_date_from_keys(
                data,
                (f"{voucher_type}DateTo", f"{field}DateTo"),
            )

        field_from = _resolve_request_date(field_from, default_from, default_to)
        field_to = _resolve_request_date(field_to, default_from, default_to)

        if not field_from:
            field_from = get_default_fetch_start_date(field) or common_from
        if not field_to:
            field_to = common_to

        validate_date_range(field_from, field_to)
        voucher_ranges[field] = (field_from, field_to)

    return voucher_ranges


def get_request_date_range(data: dict[str, Any]) -> tuple[str, str]:
    date_from = normalize_request_date(str(data.get("dateFrom") or ""))
    date_to = normalize_request_date(str(data.get("dateTo") or ""))
    default_from, default_to = get_default_date_range()

    if date_from == "first":
        date_from = default_from
    if date_to == "today":
        date_to = default_to

    if not date_from or not date_to:
        date_from = date_from or default_from
        date_to = date_to or default_to

    if not date_from or not date_to:
        raise ValueError("dateFrom and dateTo are required.")

    validate_date_range(date_from, date_to)
    return date_from, date_to


def get_request_voucher_list_params(data: dict[str, Any]) -> tuple[str, str, str]:
    """voucherType plus date range for /audit-dashboard/tally-vouchers.

    A missing dateFrom falls back to that voucher type's default start date from the env file.
    """
    voucher_type = str(data.get("voucherType") or "").strip()
    field = FIELD_BY_VOUCHER_TYPE.get(voucher_type)
    if not field:
        raise ValueError(f"Missing or unsupported voucherType. Allowed: {', '.join(VOUCHER_TYPES.values())}")

    default_from, default_to = get_default_date_range()
    type_default_from = get_default_fetch_start_date(field) or default_from
    date_from = _resolve_request_date(normalize_request_date(str(data.get("dateFrom") or "")), type_default_from, default_to)
    date_to = _resolve_request_date(normalize_request_date(str(data.get("dateTo") or "")), type_default_from, default_to)
    date_from = date_from or type_default_from
    date_to = date_to or default_to
    if not date_from or not date_to:
        raise ValueError("dateFrom and dateTo are required.")
    validate_date_range(date_from, date_to)
    return voucher_type, date_from, date_to


def status_for_error(error: Exception) -> int:
    if isinstance(error, ValueError):
        return 400
    return 500


def public_error_message(error: Exception) -> str:
    if isinstance(error, requests.RequestException):
        return f"Tally request failed: {error}"
    return str(error)


def allowed_origin(origin: str) -> str:
    if any(pattern.match(origin or "") for pattern in ALLOWED_ORIGIN_PATTERNS):
        return origin
    return "*"


class Handler(BaseHTTPRequestHandler):
    server_version = "LNPIAuditTallyHelper/1.2"

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        origin = self.headers.get("Origin", "")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", allowed_origin(origin))
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Max-Age", "86400")
        self.end_headers()
        self.wfile.write(raw)

    def _handle_voucher_list(self, data: dict[str, Any]) -> None:
        try:
            voucher_type, date_from, date_to = get_request_voucher_list_params(data)
            LOGGER.info(
                "Voucher list request from %s for %s %s to %s",
                self.client_address[0],
                voucher_type,
                date_from,
                date_to,
            )
            self._send_json(200, {"ok": True, **fetch_tally_voucher_list(voucher_type, date_from, date_to)})
        except Exception as error:
            LOGGER.exception("Voucher list fetch failed: %s", error)
            self._send_json(status_for_error(error), {"ok": False, "error": public_error_message(error)})

    def do_OPTIONS(self) -> None:
        self._send_json(200, {"ok": True})

    def do_GET(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        if path == "/health":
            LOGGER.info("Health check from %s", self.client_address[0])
            self._send_json(
                200,
                {
                    "ok": True,
                    "helper": self.server_version,
                    "endpoints": ["/audit-dashboard/tally-values", "/audit-dashboard/tally-vouchers"],
                    "tallyUrls": build_tally_url_candidates(),
                    "connectTimeoutSeconds": CONNECT_TIMEOUT,
                    "readTimeoutSeconds": REQUEST_TIMEOUT,
                    "logFile": str(LOG_FILE),
                    **get_db_health(),
                },
            )
            return
        if path == "/audit-dashboard/tally-vouchers":
            query = parse_qs(parsed_url.query)
            self._handle_voucher_list(
                {key: str((query.get(key) or [""])[0]).strip() for key in ("voucherType", "dateFrom", "dateTo")}
            )
            return
        if path == "/audit-dashboard/tally-values":
            try:
                query = parse_qs(parsed_url.query)
                data = {
                    "dateFrom": str((query.get("dateFrom") or [""])[0]).strip(),
                    "dateTo": str((query.get("dateTo") or [""])[0]).strip(),
                }
                for field in VOUCHER_TYPES:
                    data[f"{field}DateFrom"] = str((query.get(f"{field}DateFrom") or [""])[0]).strip()
                    data[f"{field}DateTo"] = str((query.get(f"{field}DateTo") or [""])[0]).strip()
                voucher_ranges = get_request_voucher_ranges(data)
                LOGGER.info(
                    "Audit dashboard GET fetch request from %s with voucher ranges %s",
                    self.client_address[0],
                    voucher_ranges,
                )
                result = fetch_tally_values(voucher_ranges)
                snapshot_from = min(from_date for from_date, _ in voucher_ranges.values())
                snapshot_to = max(to_date for _, to_date in voucher_ranges.values())
                db_result = persist_audit_snapshot(snapshot_from, snapshot_to, result)
                self._send_json(200, {"ok": True, **result, **db_result})
            except Exception as error:
                LOGGER.exception("Audit dashboard GET fetch failed: %s", error)
                self._send_json(status_for_error(error), {"ok": False, "error": public_error_message(error)})
            return
        self._send_json(404, {"ok": False, "error": "Not found"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/audit-dashboard/tally-vouchers":
            try:
                data = read_json_request(self)
            except Exception as error:
                self._send_json(status_for_error(error), {"ok": False, "error": public_error_message(error)})
                return
            self._handle_voucher_list(data)
            return
        if path != "/audit-dashboard/tally-values":
            self._send_json(404, {"ok": False, "error": "Not found"})
            return

        try:
            data = read_json_request(self)
            voucher_ranges = get_request_voucher_ranges(data)
            LOGGER.info(
                "Audit dashboard fetch request from %s with voucher ranges %s",
                self.client_address[0],
                voucher_ranges,
            )
            result = fetch_tally_values(voucher_ranges)
            snapshot_from = min(from_date for from_date, _ in voucher_ranges.values())
            snapshot_to = max(to_date for _, to_date in voucher_ranges.values())
            db_result = persist_audit_snapshot(snapshot_from, snapshot_to, result)
            self._send_json(200, {"ok": True, **result, **db_result})
        except Exception as error:
            LOGGER.exception("Audit dashboard fetch failed: %s", error)
            self._send_json(status_for_error(error), {"ok": False, "error": public_error_message(error)})

    def log_message(self, format: str, *args: Any) -> None:
        LOGGER.info("%s | %s", self.address_string(), format % args)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    if args.once or args.date_from or args.date_to:
        try:
            run_once(args.date_from, args.date_to)
        except Exception as error:
            LOGGER.exception("One-shot fetch failed: %s", error)
            print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False, indent=2))
            raise SystemExit(1) from error
        return

    if AUTO_FETCH_ON_START:
        fetch_succeeded = auto_fetch_default_date_range()
        if EXIT_AFTER_AUTO_FETCH:
            if fetch_succeeded:
                LOGGER.info("Data fetch is complete. Closing the application for a clean next run.")
                return
            LOGGER.error("Data fetch did not complete successfully. Closing with an error status.")
            raise SystemExit(1)

    server = ThreadingHTTPServer((HELPER_HOST, HELPER_PORT), Handler)
    LOGGER.info("LNPI Audit Tally Helper running at http://%s:%s", HELPER_HOST, HELPER_PORT)
    LOGGER.info("Log file: %s", LOG_FILE)
    LOGGER.info("Checking Tally XML/HTTP candidates when requested: %s", ", ".join(build_tally_url_candidates()))
    LOGGER.info("Default chunk size: %s days (LNPI_AUDIT_CHUNK_DAYS)", CHUNK_SIZE_DAYS)
    default_from, default_to = get_default_date_range()
    if default_from:
        LOGGER.info(
            "Default date range when omitted: %s to %s",
            default_from,
            default_to,
        )
    else:
        LOGGER.info("No default date range configured; dateFrom/dateTo must be provided.")
    if AUTO_FETCH_ON_START:
        LOGGER.info("Auto-fetch on startup is enabled (LNPI_AUDIT_AUTO_FETCH_ON_START).")
    else:
        LOGGER.info("Auto-fetch on startup is disabled; server will wait for an API request.")
    LOGGER.info("Server mode: send GET or POST to /audit-dashboard/tally-values with dateFrom and dateTo.")
    LOGGER.info("Voucher compare: GET /audit-dashboard/tally-vouchers?voucherType=Purchase&dateFrom=YYYY-MM-DD&dateTo=YYYY-MM-DD")
    LOGGER.info("Or use --once --date-from YYYY-MM-DD --date-to YYYY-MM-DD to fetch immediately and exit.")
    server.serve_forever()


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        LOGGER.info("Stopped by keyboard interrupt.")
        sys.exit(0)

    finally:
        logging.shutdown()
