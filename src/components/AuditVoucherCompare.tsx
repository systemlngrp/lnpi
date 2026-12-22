import React, { useEffect, useMemo, useState } from "react";
import { cn } from "../lib/utils";
import { formatDate } from "../lib/serial";
import { ExcelExport } from "./ExcelExport";

export type AuditVoucherType = "Purchase" | "Consumption Journal" | "Manufacturing Journal" | "Sales" | "Debit Note";

/** One app record that should exist in Tally as a voucher. */
export type AppVoucherRow = {
  id: string;
  appNo: string;
  date: string;
  party: string;
  reference: string;
  amount: number | null;
  /** Tally voucher numbers this record may have been posted under. */
  voucherNoKeys: string[];
  /** Phrases our posting scripts write into the Tally narration, e.g. "LNPI MRR 123". */
  narrationKeys: string[];
  /** Values our posting scripts write into the Tally REFERENCE field. */
  referenceKeys: string[];
  /** MRR numbers (e.g. MI/26-27/00025) the Tally helper extracts from the voucher narration. */
  mrrKeys?: string[];
};

export type TallyVoucher = {
  voucherType: string;
  voucherNumber: string;
  date: string;
  reference: string;
  party: string;
  narration: string;
  masterId: string;
  guid: string;
  mrr?: string;
  amount: number;
};

type CompareStatus = "MATCHED" | "AMOUNT DIFF" | "NOT IN TALLY" | "NOT IN APP";

type CompareRow = {
  key: string;
  app: AppVoucherRow | null;
  tally: TallyVoucher | null;
  matchedBy: string;
  difference: number | null;
  status: CompareStatus;
};

const STATUS_STYLES: Record<CompareStatus, string> = {
  MATCHED: "border-emerald-800 bg-emerald-50 text-emerald-700",
  "AMOUNT DIFF": "border-red-800 bg-red-50 text-red-700",
  "NOT IN TALLY": "border-amber-800 bg-amber-50 text-amber-700",
  "NOT IN APP": "border-fuchsia-800 bg-fuchsia-50 text-fuchsia-700",
};

function roundMoney(value: number) {
  return Number(Number(value || 0).toFixed(2));
}

function formatMoney(value: number | null) {
  if (value == null) return "-";
  return roundMoney(value).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function normalizeKey(value: unknown) {
  return String(value || "").trim().replace(/\s+/g, " ").toLowerCase();
}

function escapeRegExp(value: string) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** True when `phrase` appears in `text` and is not just the prefix of a longer number (MRR 12 vs MRR 123). */
function narrationHasPhrase(text: string, phrase: string) {
  const normalizedPhrase = normalizeKey(phrase);
  if (!normalizedPhrase) return false;
  return new RegExp(`(^|[^a-z0-9])${escapeRegExp(normalizedPhrase)}($|[^a-z0-9/-])`).test(normalizeKey(text));
}

function formatSyncTime(value: string) {
  const parsed = new Date(value);
  if (!value || Number.isNaN(parsed.getTime())) return value || "-";
  return parsed.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit", hour12: true });
}

function isWithinRange(date: string, from: string, to: string) {
  const value = String(date || "").slice(0, 10);
  if (!value) return true;
  return (!from || value >= from) && (!to || value <= to);
}

function compareVouchers(appRows: AppVoucherRow[], tallyRows: TallyVoucher[], dateFrom: string, dateTo: string): CompareRow[] {
  const used = new Set<number>();
  const byVoucherNo = new Map<string, number[]>();
  tallyRows.forEach((voucher, index) => {
    const key = normalizeKey(voucher.voucherNumber);
    if (!key) return;
    byVoucherNo.set(key, [...(byVoucherNo.get(key) || []), index]);
  });

  const takeFirst = (indexes: number[] | undefined) => indexes?.find((index) => !used.has(index));
  const findMatch = (row: AppVoucherRow): [number | undefined, string] => {
    for (const key of row.voucherNoKeys) {
      const index = takeFirst(byVoucherNo.get(normalizeKey(key)));
      if (index != null) return [index, "Voucher No"];
    }
    for (const mrr of row.mrrKeys || []) {
      const key = normalizeKey(mrr);
      if (!key) continue;
      const index = tallyRows.findIndex((voucher, i) => !used.has(i) && normalizeKey(voucher.mrr) === key);
      if (index >= 0) return [index, "MRR No"];
    }
    for (const phrase of row.narrationKeys) {
      const index = tallyRows.findIndex((voucher, i) => !used.has(i) && narrationHasPhrase(voucher.narration, phrase));
      if (index >= 0) return [index, "Narration"];
    }
    for (const reference of row.referenceKeys) {
      const key = normalizeKey(reference);
      if (!key) continue;
      const index = tallyRows.findIndex(
        (voucher, i) =>
          !used.has(i) &&
          normalizeKey(voucher.reference) === key &&
          (!row.party || !voucher.party || normalizeKey(voucher.party) === normalizeKey(row.party))
      );
      if (index >= 0) return [index, "Reference"];
    }
    return [undefined, ""];
  };

  const rows: CompareRow[] = [];
  for (const app of appRows) {
    const [index, matchedBy] = findMatch(app);
    if (index == null) {
      // Only call a record missing when it falls inside the range that was fetched from Tally.
      if (isWithinRange(app.date, dateFrom, dateTo)) {
        rows.push({ key: `app-${app.id}`, app, tally: null, matchedBy: "", difference: null, status: "NOT IN TALLY" });
      }
      continue;
    }
    used.add(index);
    const tally = tallyRows[index];
    const difference = app.amount == null ? null : roundMoney(tally.amount - app.amount);
    rows.push({
      key: `app-${app.id}`,
      app,
      tally,
      matchedBy,
      difference,
      status: difference != null && difference !== 0 ? "AMOUNT DIFF" : "MATCHED",
    });
  }
  tallyRows.forEach((tally, index) => {
    if (used.has(index)) return;
    rows.push({ key: `tally-${index}`, app: null, tally, matchedBy: "", difference: null, status: "NOT IN APP" });
  });

  const order: Record<CompareStatus, number> = { "AMOUNT DIFF": 0, "NOT IN TALLY": 1, "NOT IN APP": 2, MATCHED: 3 };
  return rows.sort(
    (a, b) =>
      order[a.status] - order[b.status] ||
      String(a.app?.date || a.tally?.date || "").localeCompare(String(b.app?.date || b.tally?.date || ""))
  );
}

export function AuditVoucherCompare({
  label,
  voucherType,
  appRows,
  tallyRows,
  lastSyncedAt,
  onClose,
}: {
  label: string;
  voucherType: AuditVoucherType;
  appRows: AppVoucherRow[];
  /** Vouchers of this type saved by the Tally audit sync (audit_tally_vouchers table). */
  tallyRows: TallyVoucher[];
  lastSyncedAt: string;
  onClose: () => void;
}) {
  // Default to the range the Tally sync actually covers, so app records outside it are not
  // reported as "not in Tally".
  const syncedRange = useMemo(() => {
    const dates = tallyRows.map((row) => String(row.date || "").slice(0, 10)).filter(Boolean).sort();
    return { from: dates[0] || "", to: dates[dates.length - 1] || "" };
  }, [tallyRows]);
  const [dateFrom, setDateFrom] = useState(syncedRange.from);
  const [dateTo, setDateTo] = useState(syncedRange.to);
  const [onlyIssues, setOnlyIssues] = useState(true);
  const [search, setSearch] = useState("");

  // The synced vouchers load after the panel opens; follow the synced range when it arrives.
  useEffect(() => {
    setDateFrom(syncedRange.from);
    setDateTo(syncedRange.to);
  }, [syncedRange.from, syncedRange.to]);

  const compareRows = useMemo(() => {
    const tallyInRange = tallyRows.filter((row) => isWithinRange(row.date, dateFrom, dateTo));
    return compareVouchers(appRows, tallyInRange, dateFrom, dateTo);
  }, [appRows, dateFrom, dateTo, tallyRows]);

  const counts = useMemo(() => {
    const result: Record<CompareStatus, number> = { MATCHED: 0, "AMOUNT DIFF": 0, "NOT IN TALLY": 0, "NOT IN APP": 0 };
    compareRows.forEach((row) => {
      result[row.status] += 1;
    });
    return result;
  }, [compareRows]);

  const visibleRows = useMemo(() => {
    const term = normalizeKey(search);
    return compareRows.filter((row) => {
      if (onlyIssues && row.status === "MATCHED") return false;
      if (!term) return true;
      return [
        row.app?.appNo,
        row.app?.party,
        row.app?.reference,
        row.tally?.voucherNumber,
        row.tally?.party,
        row.tally?.reference,
        row.tally?.narration,
      ].some((value) => normalizeKey(value).includes(term));
    });
  }, [compareRows, onlyIssues, search]);

  const excelRows = useMemo(
    () =>
      visibleRows.map((row) => ({
        Status: row.status,
        "App No": row.app?.appNo || "",
        "App Date": row.app?.date ? formatDate(row.app.date) : "",
        "App Party": row.app?.party || "",
        "App Reference": row.app?.reference || "",
        "App Amount": row.app?.amount ?? "",
        "Tally Voucher No": row.tally?.voucherNumber || "",
        "Tally Date": row.tally?.date ? formatDate(row.tally.date) : "",
        "Tally Party": row.tally?.party || "",
        "Tally Reference": row.tally?.reference || "",
        "Tally Amount": row.tally?.amount ?? "",
        Difference: row.difference ?? "",
        "Matched By": row.matchedBy,
        "Tally Narration": row.tally?.narration || "",
      })),
    [visibleRows]
  );

  const th = "px-2 py-2 text-[10px] font-black uppercase tracking-[0.12em] text-slate-700 whitespace-nowrap";
  const td = "px-2 py-2 text-xs font-bold text-slate-900 whitespace-nowrap";

  return (
    <section className="overflow-hidden rounded-xl border-2 border-slate-900 bg-white shadow-[4px_4px_0px_0px_rgba(15,23,42,1)]">
      <div className="flex items-center justify-between gap-3 border-b-2 border-slate-900 bg-gradient-to-r from-slate-950 via-slate-900 to-indigo-950 px-3 py-2 text-[11px] font-black uppercase tracking-[0.16em] text-white">
        <span>
          Voucher Compare: {label} <span className="text-slate-300">(Tally {voucherType})</span>
        </span>
        <button type="button" onClick={onClose} className="rounded border border-white/40 px-2 py-0.5 text-[10px] hover:bg-white/10">
          Close
        </button>
      </div>

      <div className="flex flex-wrap items-end gap-3 border-b border-slate-200 px-3 py-3">
        <label className="text-[10px] font-black uppercase tracking-wide text-slate-600">
          From
          <input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} className="mt-1 block rounded border-2 border-slate-900 px-2 py-1 text-xs font-bold" />
        </label>
        <label className="text-[10px] font-black uppercase tracking-wide text-slate-600">
          To
          <input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} className="mt-1 block rounded border-2 border-slate-900 px-2 py-1 text-xs font-bold" />
        </label>
        <button
          type="button"
          onClick={() => {
            setDateFrom(syncedRange.from);
            setDateTo(syncedRange.to);
          }}
          className="rounded border-2 border-slate-900 bg-white px-2 py-1 text-[10px] font-black uppercase shadow-[2px_2px_0px_0px_rgba(15,23,42,1)]"
        >
          Full Synced Range
        </button>
        <span className="text-[10px] font-bold uppercase text-slate-500">
          App records: {appRows.length} | Tally vouchers synced: {tallyRows.length} | Last Tally sync: {formatSyncTime(lastSyncedAt)}
        </span>
      </div>

      {tallyRows.length > 0 ? (
        <>
          <div className="flex flex-wrap items-center gap-2 border-b border-slate-200 px-3 py-2">
            {(Object.keys(counts) as CompareStatus[]).map((status) => (
              <span key={status} className={cn("inline-flex rounded-full border px-2 py-1 text-[10px] font-black uppercase", STATUS_STYLES[status])}>
                {status}: {counts[status]}
              </span>
            ))}
            <div className="ml-auto flex items-center gap-2">
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search no / party / ref"
                className="w-44 rounded border-2 border-slate-900 px-2 py-1 text-xs font-bold"
              />
              <label className="flex items-center gap-1 text-[10px] font-black uppercase text-slate-700">
                <input type="checkbox" checked={onlyIssues} onChange={(e) => setOnlyIssues(e.target.checked)} />
                Only issues
              </label>
              <ExcelExport data={excelRows} fileName={`Voucher_Compare_${voucherType.replace(/\s+/g, "_")}`} sheetName="Voucher Compare" className="h-7 px-2 py-0 text-[10px]" />
            </div>
          </div>

          <div className="max-h-[600px] overflow-auto">
            <table className="min-w-full border-collapse text-xs">
              <thead className="sticky top-0 z-10 bg-slate-100">
                <tr className="divide-x divide-slate-900 border-b border-slate-900">
                  <th rowSpan={2} className={cn(th, "text-left")}>Status</th>
                  <th colSpan={5} className={cn(th, "bg-indigo-50 text-center text-indigo-900")}>App</th>
                  <th colSpan={5} className={cn(th, "text-center")}>Tally</th>
                  <th rowSpan={2} className={cn(th, "text-right")}>Difference</th>
                  <th rowSpan={2} className={cn(th, "text-left")}>Matched By</th>
                </tr>
                <tr className="divide-x divide-slate-900 border-b-2 border-slate-900">
                  <th className={cn(th, "bg-indigo-50 text-left")}>No</th>
                  <th className={cn(th, "bg-indigo-50 text-left")}>Date</th>
                  <th className={cn(th, "bg-indigo-50 text-left")}>Party</th>
                  <th className={cn(th, "bg-indigo-50 text-left")}>Ref</th>
                  <th className={cn(th, "bg-indigo-50 text-right")}>Amount</th>
                  <th className={cn(th, "text-left")}>Voucher No</th>
                  <th className={cn(th, "text-left")}>Date</th>
                  <th className={cn(th, "text-left")}>Party</th>
                  <th className={cn(th, "text-left")}>Ref</th>
                  <th className={cn(th, "text-right")}>Amount</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-300 bg-white">
                {visibleRows.length === 0 ? (
                  <tr>
                    <td colSpan={13} className="px-6 py-8 text-center text-xs font-black uppercase tracking-wide text-emerald-700">
                      {onlyIssues ? "No issues found. Every voucher matches." : "No vouchers found."}
                    </td>
                  </tr>
                ) : (
                  visibleRows.map((row) => (
                    <tr key={row.key} className={cn("divide-x divide-slate-200", row.status !== "MATCHED" && "bg-red-50/40")}>
                      <td className={td}>
                        <span className={cn("inline-flex rounded-full border px-2 py-0.5 text-[9px] font-black uppercase", STATUS_STYLES[row.status])}>{row.status}</span>
                      </td>
                      <td className={cn(td, "bg-indigo-50/40 text-indigo-900")}>{row.app?.appNo || "-"}</td>
                      <td className={cn(td, "bg-indigo-50/40")}>{row.app?.date ? formatDate(row.app.date) : "-"}</td>
                      <td className={cn(td, "max-w-[220px] truncate bg-indigo-50/40")} title={row.app?.party}>{row.app?.party || "-"}</td>
                      <td className={cn(td, "bg-indigo-50/40")}>{row.app?.reference || "-"}</td>
                      <td className={cn(td, "bg-indigo-50/40 text-right font-black text-indigo-800")}>{row.app ? formatMoney(row.app.amount) : "-"}</td>
                      <td className={cn(td, "font-black")}>{row.tally?.voucherNumber || "-"}</td>
                      <td className={td}>{row.tally?.date ? formatDate(row.tally.date) : "-"}</td>
                      <td className={cn(td, "max-w-[220px] truncate")} title={row.tally?.party}>{row.tally?.party || "-"}</td>
                      <td className={cn(td, "max-w-[160px] truncate")} title={row.tally?.narration ? `Narration: ${row.tally.narration}` : undefined}>{row.tally?.reference || "-"}</td>
                      <td className={cn(td, "text-right font-black")}>{row.tally ? formatMoney(row.tally.amount) : "-"}</td>
                      <td className={cn(td, "text-right font-black", row.difference ? "text-red-700" : "text-emerald-700")}>{formatMoney(row.difference)}</td>
                      <td className={cn(td, "text-[10px] uppercase text-slate-500")}>{row.matchedBy || "-"}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </>
      ) : (
        <div className="px-3 py-6 text-center text-xs font-bold uppercase text-slate-500">
          No {voucherType} vouchers synced from Tally yet. Run the Tally audit helper on the Tally PC; it saves every voucher here.
        </div>
      )}
    </section>
  );
}
