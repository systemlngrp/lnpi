import { useEffect, useState } from "react";
import { normalizeItemStatus, type ItemStatus } from "../lib/itemStatus";

export function ItemStatusSelect({
  entity,
  id,
  itemName,
  value,
  onSaved,
}: {
  entity: "npd" | "php_item_master" | "plate_item_master";
  id: string;
  itemName: string;
  value: unknown;
  onSaved?: () => void | Promise<void>;
}) {
  const savedStatus = normalizeItemStatus(value);
  const [status, setStatus] = useState<ItemStatus>(savedStatus);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    setStatus(savedStatus);
  }, [savedStatus]);

  const handleChange = async (next: ItemStatus) => {
    const previous = status;
    setStatus(next);
    setSaving(true);
    setError("");
    try {
      const token = window.localStorage.getItem("authToken") || "";
      const response = await fetch(`/api/${entity.replace(/_/g, "-")}/${encodeURIComponent(id)}/item-status`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
        body: JSON.stringify({ itemStatus: next }),
      });
      if (!response.ok) {
        const errorData = await response.json().catch(() => ({}));
        throw new Error(errorData.error || "Failed to save status.");
      }
      window.dispatchEvent(new CustomEvent(`sync-data-${entity}`));
      await onSaved?.();
    } catch (err) {
      setStatus(previous);
      setError((err as Error).message || "Failed to save status.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="flex flex-col gap-1">
      <select
        value={status}
        onChange={(event) => void handleChange(event.target.value as ItemStatus)}
        disabled={saving}
        aria-label={`Active or inactive for ${itemName}`}
        className={`w-24 rounded border px-2 py-1 text-xs font-bold disabled:opacity-50 ${
          status === "Inactive" ? "border-red-700 bg-red-50 text-red-700" : "border-green-700 bg-green-50 text-green-700"
        }`}
      >
        <option value="Active">Active</option>
        <option value="Inactive">Inactive</option>
      </select>
      {error ? <span role="alert" className="text-xs text-red-700">{error}</span> : null}
    </div>
  );
}
