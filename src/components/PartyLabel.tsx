import { AlertTriangle } from "lucide-react";
import { Company, Supplier } from "../types";
import { resolveParty } from "../lib/partyResolver";

export function PartyLabel({
  id,
  suppliers,
  companies,
  className = "",
}: {
  id?: unknown;
  suppliers?: Supplier[];
  companies?: Company[];
  className?: string;
}) {
  const party = resolveParty(id, suppliers, companies);
  if (party.found) return <span className={className}>{party.label}</span>;

  return (
    <span className={`inline-flex items-center gap-1 text-amber-700 ${className}`} title={party.label}>
      <AlertTriangle size={13} aria-hidden="true" />
      {party.label}
    </span>
  );
}
