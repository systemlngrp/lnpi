import { Company, Supplier } from "../types";

export type PartyKind = "Supplier" | "Company";

export type PartyResolution = {
  id: string;
  label: string;
  kind?: PartyKind;
  found: boolean;
};

function normalizeId(value: unknown) {
  return String(value ?? "").trim().toLowerCase();
}

export function resolveParty(
  rawId: unknown,
  suppliers: Supplier[] = [],
  companies: Company[] = []
): PartyResolution {
  const id = String(rawId ?? "").trim();
  if (!id) return { id: "", label: "Unknown party (missing ID)", found: false };

  const key = normalizeId(id);
  const supplier = suppliers.find((entry) => normalizeId(entry.id) === key);
  if (supplier) return { id, label: supplier.name || id, kind: "Supplier", found: true };

  const company = companies.find((entry) => normalizeId(entry.id) === key);
  if (company) return { id, label: company.name || id, kind: "Company", found: true };

  return { id, label: `Unknown party (ID: ${id})`, found: false };
}

export function getPartyDisplayName(rawId: unknown, suppliers: Supplier[] = [], companies: Company[] = []) {
  return resolveParty(rawId, suppliers, companies).label;
}
