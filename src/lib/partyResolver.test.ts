import { describe, expect, it } from "vitest";
import { Company, Supplier } from "../types";
import { resolveParty } from "./partyResolver";

const supplier: Supplier = { id: "SUP-1", name: "Supplier One" };
const company: Company = { id: "CUS-1", name: "Customer One" };

describe("resolveParty", () => {
  it("resolves suppliers before companies", () => {
    expect(resolveParty("SUP-1", [supplier], [company])).toMatchObject({ label: "Supplier One", kind: "Supplier", found: true });
  });

  it("resolves companies/customers", () => {
    expect(resolveParty("CUS-1", [], [company])).toMatchObject({ label: "Customer One", kind: "Company", found: true });
  });

  it("normalizes identifier whitespace and case", () => {
    expect(resolveParty("  sup-1 ", [supplier], [])).toMatchObject({ label: "Supplier One", found: true });
  });

  it("reports missing identifiers", () => {
    expect(resolveParty("  ", [supplier], [])).toMatchObject({ label: "Unknown party (missing ID)", found: false });
  });

  it("retains unknown identifiers for tracing", () => {
    expect(resolveParty("LEGACY-9", [], [])).toMatchObject({ label: "Unknown party (ID: LEGACY-9)", id: "LEGACY-9", found: false });
  });

  it("gives suppliers precedence when IDs overlap", () => {
    expect(resolveParty("same", [{ id: "same", name: "Supplier Match" }], [{ id: "SAME", name: "Company Match" }])).toMatchObject({ label: "Supplier Match", kind: "Supplier" });
  });
});
