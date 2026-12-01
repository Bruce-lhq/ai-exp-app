import { api } from "../../app/api";

export type TrialDraft = {
  machine: string; task: string; model: string; scale: string; param: string;
  split: "dev" | "test"; seed: number; order: string; lr: number;
};
type TrialStatus = "queued" | "submitting" | "submitted" | "failed" | "unknown";
type Receipt = { request_id: string; status: TrialStatus; error?: string; run_id?: string };
export type Ticket = {
  id: string; title: string; draft: TrialDraft; status: TrialStatus | "pending"; error?: string; runId?: string;
};

const key = "matrix.trials.v1";
function read(): Ticket[] {
  try {
    const parsed = JSON.parse(localStorage.getItem(key) || "[]");
    if (!Array.isArray(parsed)) return [];
    const active = parsed.filter((row: Ticket) => row && row.status !== "submitted");
    if (active.length !== parsed.length) localStorage.setItem(key, JSON.stringify(active));
    return active;
  } catch { return []; }
}
let tickets = read();
const inFlight = new Set<string>();
const listeners = new Set<() => void>();
const changed = () => listeners.forEach(listener => listener());
const reload = (event: StorageEvent) => {
  if (event.key === key) { tickets = read(); changed(); }
};
export function subscribeTickets(listener: () => void) {
  listeners.add(listener);
  if (listeners.size === 1) window.addEventListener("storage", reload);
  return () => { listeners.delete(listener); if (!listeners.size) window.removeEventListener("storage", reload); };
}
export const ticketSnapshot = () => tickets;
function save(next: Ticket[]) {
  localStorage.setItem(key, JSON.stringify(next)); tickets = next; changed();
}
function update(id: string, values: Partial<Ticket>) {
  save(read().map(row => row.id === id ? { ...row, ...values } : row));
}
async function exchange(ticket: Ticket, submit: boolean) {
  if (inFlight.has(ticket.id)) return;
  inFlight.add(ticket.id);
  try {
    const receipt = submit
      ? await api<Receipt>("/api/matrix/trials", { ...ticket.draft, request_id: ticket.id }, "POST", { background: true, timeoutMs: 20_000 })
      : await api<Receipt>("/api/matrix/trials/" + encodeURIComponent(ticket.id), undefined, "GET", { background: true });
    if (receipt.request_id !== ticket.id) throw new Error("后台回执编号与请求不一致");
    if (receipt.status === "submitted") {
      save(read().filter(row => row.id !== ticket.id));
      window.dispatchEvent(new Event("matrix-trial-updated"));
    } else {
      update(ticket.id, { status: receipt.status, error: receipt.error, runId: receipt.run_id });
      if (ticket.status !== receipt.status) window.dispatchEvent(new Event("matrix-trial-updated"));
    }
  } catch (error) {
    const code = (error as { status?: number }).status;
    const rejected = submit && code !== undefined && code >= 400 && code < 500;
    const status = submit ? rejected ? "failed" : "unknown" : ticket.status;
    update(ticket.id, { status, error: (error as Error).message });
  } finally { inFlight.delete(ticket.id); }
}

export function submitTrial(draft: TrialDraft, title: string) {
  const rows = read();
  const same = rows.find(row => Object.entries(draft).every(([k, v]) => row.draft[k as keyof TrialDraft] === v));
  if (same) return { id: same.id, reused: true };
  const ticket: Ticket = { id: crypto.randomUUID(), draft, title, status: "pending" };
  save([ticket, ...rows]);
  void exchange(ticket, true);
  return { id: ticket.id, reused: false };
}

export function refreshTickets() {
  for (const row of read()) {
    if (row.status === "pending") void exchange(row, true);
    else if (!document.hidden && ["queued", "submitting"].includes(row.status)) void exchange(row, false);
  }
}
export function retryTicket(ticket: Ticket) {
  if (inFlight.has(ticket.id)) return;
  update(ticket.id, { status: "pending", error: undefined });
  void exchange(ticket, true);
}
export function dismissTicket(id: string) {
  save(read().filter(row => row.id !== id || !["failed", "unknown", "submitted"].includes(row.status)));
}
