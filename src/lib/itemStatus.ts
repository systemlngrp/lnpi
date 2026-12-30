export type ItemStatus = "Active" | "Inactive";

export function normalizeItemStatus(value: unknown): ItemStatus {
  return String(value ?? "").trim().toLowerCase() === "inactive" ? "Inactive" : "Active";
}
