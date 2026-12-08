import { Production } from "../types";

type LeastGsmJobFilter = (production: Production) => boolean;

/**
 * Least GSM per ERP code.
 * Item master "GSM Least Cost" wins when it is set (> 0); otherwise falls back to
 * the lowest GSM found in (non-cancelled) production history for that ERP.
 */
export function buildErpLeastGsmMap(
  productions: Production[],
  itemMasterLeastGsm: Map<string, number>,
  includeJob: LeastGsmJobFilter = () => true
) {
  const map = new Map<string, number>();
  productions.forEach((production) => {
    if (production.status === "Cancelled" || production.cancelTimestamp) return;
    if (!includeJob(production)) return;
    const erp = String(production.erpCode || "").trim();
    const gsm = Number(production.gsm || 0);
    if (erp && gsm > 0 && (!map.has(erp) || gsm < map.get(erp)!)) {
      map.set(erp, gsm);
    }
  });
  itemMasterLeastGsm.forEach((value, erp) => map.set(erp, value));
  return map;
}
