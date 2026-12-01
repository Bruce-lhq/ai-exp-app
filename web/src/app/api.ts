import type { ProgressTiming } from "../features/monitor/eta";

import { machinePath } from "./machine";
export { machinePath } from "./machine";
let sessionRenewal: Promise<void> | undefined;
async function renewSession() {
  if (!sessionRenewal) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 20000);
    sessionRenewal = fetch("/", { credentials: "same-origin", cache: "no-store", signal: controller.signal })
      .then((response) => {
        if (!response.ok) throw new Error("无法重新连接本地服务");
      })
      .finally(() => { clearTimeout(timer); sessionRenewal = undefined; });
  }
  return sessionRenewal;
}
export async function api<T = any>(
  path: string,
  body?: unknown,
  method?: string,
  options: { background?: boolean; signal?: AbortSignal; timeoutMs?: number; machine?: string } = {},
): Promise<T> {
  const requestMethod = method || (body === undefined ? "GET" : "POST");
  const payload = body === undefined && requestMethod !== "GET" ? {} : body;
  const timeoutMs = options.timeoutMs ?? (requestMethod === "GET" ||
    (path.endsWith("/schema") && (body as any)?.refresh === false) ||
    path === "/api/analysis/series" ? 20000 : 0);
  const controller = new AbortController();
  const cancel = () => controller.abort();
  if (options.signal?.aborted) cancel();
  options.signal?.addEventListener("abort", cancel, { once: true });
  let timedOut = false;
  const timer = timeoutMs > 0 ? setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs) : undefined;
  const local = path.startsWith("/api/analysis/") && !(body as any)?.live_ids?.length ||
    path.startsWith("/api/templates") || path.startsWith("/api/notifications") ||
    path === "/api/connection" || path === "/api/settings/local" ||
    (path.startsWith("/api/history") && requestMethod === "GET");
  const loading = (delta: number) => {
    if (!local && !options.background && typeof window !== "undefined")
      window.dispatchEvent(new CustomEvent("ai-exp-loading", { detail: delta }));
  };
  loading(1);
  let response: Response;
  try {
    const request = () => fetch(options.machine === undefined ? machinePath(path) : options.machine ? "/api/machines/" + encodeURIComponent(options.machine) + path : path, {
      method: requestMethod,
      credentials: "same-origin",
      signal: controller.signal,
      headers:
        payload === undefined ? undefined : { "Content-Type": "application/json" },
      body: payload === undefined ? undefined : JSON.stringify(payload),
    });
    response = await request();
    if (response.status === 403) {
      const error = await response.clone().json().catch(() => null);
      if (error?.detail === "请从应用首页打开工作台") {
        await renewSession();
        response = await request();
      }
    }
    if (!response.ok) {
      let message;
      try {
        const error = await response.json();
        message =
          typeof error.detail === "string"
            ? error.detail
            : JSON.stringify(error.detail || error.error || error);
      } catch {
        message = response.statusText;
      }
      throw Object.assign(new Error(message || `请求失败 (${response.status})`), { status: response.status });
    }
    if (response.status === 204) return undefined as T;
    return await response.json();
  } catch (error) {
    if (timedOut) throw new Error("连接超时，数据尚未加载。请检查 网络和 SSH 转发，恢复连接后重试。");
    throw error;
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener("abort", cancel);
    loading(-1);
  }
}
export function download(
  content: string,
  name: string,
  type = "text/plain;charset=utf-8",
) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
export function items<T = any>(data: any, key = "items"): T[] {
  return Array.isArray(data) ? data : data?.[key] || [];
}
export type Project = { id: string; name: string; host: string; path: string };
export type Parameters = {
  project_id?: string;
  display_name?: string;
  resume?: { ticket: string; path: string; tokens_seen?: number; step?: number };
  training: Record<string, any>;
  runtime: { gpu_count: number };
};
export type Field = {
  key: string;
  kind: string;
  default: any;
  has_default: boolean;
  required?: boolean;
  nullable?: boolean;
  choices?: any[];
  visible_when?: { field: string; values: unknown[] };
  value_aliases?: { from: any; to: any; resume_to?: any }[];
  layerwise?: { length_field: string; attractor_count_field?: string; element_type: string; allow_inf?: boolean; discriminator?: string; length_defaults?: Record<string, number>; backbones?: string[] };
  aliases?: (string | { key: string; nonzero_precedence?: boolean; backbones?: string[] })[];
  choices_when?: { field: string; cases: Record<string, any[]>; allow_on_resume?: boolean };
  multi_select?: { options: string[]; single?: { field: string; value: string; label: string } };
  help?: string;
  group?: string;
  constraints?: { min?: number; max?: number; exclusive_min?: number };
};
export type Run = {
  id: string;
  run_id?: string;
  remote_path?: string;
  ssh_alias?: string;
  display_name: string;
  status: string;
  parameters?: Parameters;
  gpu_ids?: number[];
  project_id?: string;
  sync_status?: string;
  archived?: boolean;
  tags?: string[];
  notes?: string;
  progress?: string;
  remaining?: string;
  attempt_started_at?: number;
  progress_timing?: ProgressTiming | null;
  queue_name?: string;
  external?: boolean;
  adopted?: boolean;
  edit?: { owner: string; token: string; revision: number };
};
