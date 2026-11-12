import { useMemo } from "react";
import { AlertTriangle } from "lucide-react";
import { useAuth } from "../auth/AuthContext";
import { useData } from "../hooks/useData";
import { Company, GateEntry, MaterialIn, Supplier } from "../types";
import { resolveParty } from "../lib/partyResolver";

type DiagnosticRow = {
  id: string;
  kind: string;
  status: string;
  recordNo: string;
  queue: string;
  sourceAction: string;
};

export function PartyReferenceDiagnostics() {
  const { user } = useAuth();
  const [materialIn] = useData<MaterialIn>("material-in", []);
  const [gateEntries] = useData<GateEntry>("gate-entries", []);
  const [suppliers] = useData<Supplier>("suppliers", []);
  const [companies] = useData<Company>("companies", []);

  const rows = useMemo<DiagnosticRow[]>(() => {
    const result: DiagnosticRow[] = [];
    const add = (id: unknown, kind: string, status: string, recordNo: string, queue: string) => {
      const party = resolveParty(id, suppliers, companies);
      if (party.found) return;
      result.push({
        id: party.id || "(missing)",
        kind,
        status: status || "-",
        recordNo: recordNo || "-",
        queue,
        sourceAction: "Create or restore the matching Supplier/Company master record.",
      });
    };

    gateEntries.filter((entry) => !entry.mrrId && entry.status !== "Cancelled").forEach((entry) =>
      add(entry.supplierId, "Gate Entry", entry.status || "Pending", entry.gateEntryNo, "Pending MRR")
    );
    materialIn.forEach((entry) => {
      const status = String(entry.status || "");
      if (["Pending PH", "Pending Accounts", "Pending MD"].includes(status)) {
        add(entry.supplierId, "MRR", status, entry.transactionNo, "Pending MRR Approval");
      }
      if (entry.mrrType === "Rejection In" && !entry.creditTallyTimestamp) {
        add(entry.supplierId, "MRR", status, entry.transactionNo, "Pending Credit Note / Rejection In");
      }
      if (entry.debitNote && !entry.debitTallySync) {
        add(entry.supplierId, "MRR", status, entry.transactionNo, "Pending Debit Note");
      }
      if (status === "Pending Tally" && entry.mrrType !== "Rejection In") {
        add(entry.supplierId, "MRR", status, entry.transactionNo, "Pending MRR Tally Posting");
      }
    });
    return result;
  }, [companies, gateEntries, materialIn, suppliers]);

  if (user?.role !== "Admin") {
    return <div className="rounded border border-red-300 bg-red-50 p-6 font-bold text-red-800">Admin access required.</div>;
  }

  return (
    <div className="space-y-6">
      <div className="border-b border-black pb-4">
        <h2 className="text-xl font-bold uppercase tracking-tight">Party Reference Diagnostics</h2>
        <p className="mt-1 text-sm text-slate-600">Unresolved supplier/customer references in pending queues. No records are modified here.</p>
      </div>
      <div className="flex items-center gap-2 rounded border border-amber-300 bg-amber-50 p-4 font-bold text-amber-800">
        <AlertTriangle size={18} /> {rows.length} unresolved reference{rows.length === 1 ? "" : "s"}
      </div>
      <div className="overflow-x-auto rounded border border-black bg-white">
        <table className="min-w-full border-collapse text-sm">
          <thead className="bg-slate-100 text-left text-xs font-bold uppercase">
            <tr>{["Party ID", "Entity", "Status", "Record", "Queue", "Suggested action"].map((heading) => <th key={heading} className="border-b border-black px-4 py-3">{heading}</th>)}</tr>
          </thead>
          <tbody>
            {rows.length === 0 ? <tr><td colSpan={6} className="p-10 text-center font-bold text-emerald-700">No unresolved party references found.</td></tr> : rows.map((row, index) => (
              <tr key={`${row.queue}-${row.recordNo}-${row.id}-${index}`} className="border-b border-slate-200 align-top">
                <td className="px-4 py-3 font-mono text-amber-700">{row.id}</td>
                <td className="px-4 py-3">{row.kind}</td>
                <td className="px-4 py-3">{row.status}</td>
                <td className="px-4 py-3 font-bold">{row.recordNo}</td>
                <td className="px-4 py-3">{row.queue}</td>
                <td className="px-4 py-3">{row.sourceAction}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
