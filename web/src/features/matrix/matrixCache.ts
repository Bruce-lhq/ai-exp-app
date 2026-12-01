import type { Catalog } from "./projection";

export type Snapshot = { catalog: Catalog; savedAt: number | null };
// IndexedDB separates localhost origins. All machine views use this same global endpoint.
const key = "/api/matrix";
const store = "snapshots";
let recent: Snapshot | null = null;
export const recentSnapshot = () => recent;

export const validTimestamp = (value: unknown): value is number =>
  typeof value === "number" && value > 0 && Number.isFinite(new Date(value).getTime());

export function usableCatalog(value: unknown): value is Catalog {
  if (!value || typeof value !== "object") return false;
  const c = value as Catalog;
  const names = (v: unknown) => Array.isArray(v) && v.every(n => n && typeof n.id === "string" && typeof n.label === "string");
  const group = (v: unknown) => !!v && typeof v === "object" &&
    ["task","model","scale","param"].every(k => typeof (v as Record<string, unknown>)[k] === "string");
  const recipe = (r: Catalog["defaults"][number]) => group(r) && Number.isFinite(r.lr) &&
    (!r.candidate_lrs || Array.isArray(r.candidate_lrs) && r.candidate_lrs.every(Number.isFinite));
  return c.version === 1 && names(c.tasks) && c.tasks.every(t => Array.isArray(t.orders) && t.orders.every(o => typeof o === "string"))
    && names(c.models) && Array.isArray(c.scales) && c.scales.every(s => typeof s === "string")
    && Array.isArray(c.records) && c.records.every(r => group(r) && !!r.metrics && typeof r.metrics === "object" && Object.values(r.metrics).every(Number.isFinite) && Number.isFinite(r.lr) && typeof r.source === "string")
    && Array.isArray(c.defaults) && c.defaults.every(recipe)
    && (!c.activity || Array.isArray(c.activity) && c.activity.every(a => group(a) && typeof a.machine === "string" && typeof a.run_id === "string"))
    && (!c.stars || Array.isArray(c.stars) && c.stars.every(s => group(s) && Number.isFinite(s.lr)))
    && (!c.published_defaults || Array.isArray(c.published_defaults) && c.published_defaults.every(recipe))
    && (!c.unavailable || Array.isArray(c.unavailable) && c.unavailable.every(u => u && typeof u.reason === "string"))
    && (!c.warnings || Array.isArray(c.warnings) && c.warnings.every(w => typeof w === "string"))
    && (!c.metric_notes || typeof c.metric_notes === "object" && Object.values(c.metric_notes).every(v => typeof v === "string"));
}

function database(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const opening = indexedDB.open("ai-experiment.matrix", 1);
    opening.onupgradeneeded = () => opening.result.createObjectStore(store);
    opening.onsuccess = () => resolve(opening.result);
    opening.onerror = () => reject(opening.error);
  });
}

export async function readSnapshot(): Promise<Snapshot | null> {
  try {
    const db = await database();
    try {
      return await new Promise<Snapshot | null>((resolve, reject) => {
        const request = db.transaction(store).objectStore(store).get(key);
        request.onsuccess = () => {
          const row = request.result;
          const saved: Snapshot | null = row && (row.savedAt === null || validTimestamp(row.savedAt)) && usableCatalog(row.catalog) ? row : null;
          if (saved && (!recent || (saved.savedAt ?? 0) > (recent.savedAt ?? 0))) recent = saved;
          resolve(saved);
        };
        request.onerror = () => reject(request.error);
      });
    } finally { db.close(); }
  } catch { return null; }
}

export async function saveSnapshot(snapshot: Snapshot) {
  if (recent && (recent.savedAt ?? 0) > (snapshot.savedAt ?? 0)) return;
  recent = snapshot;
  try {
    const db = await database();
    try {
      await new Promise<void>((resolve, reject) => {
        const tx = db.transaction(store, "readwrite");
        const objectStore = tx.objectStore(store);
        const previous = objectStore.get(key);
        previous.onsuccess = () => {
          if (!previous.result || !validTimestamp(previous.result.savedAt) || previous.result.savedAt <= (snapshot.savedAt ?? 0)) objectStore.put(snapshot, key);
        };
        tx.oncomplete = () => resolve();
        tx.onabort = () => reject(tx.error);
        tx.onerror = () => reject(tx.error);
      });
    } finally { db.close(); }
  } catch { /* The current catalog remains usable if persistent storage is unavailable. */ }
}
