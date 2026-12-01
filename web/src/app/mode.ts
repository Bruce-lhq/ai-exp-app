import { useCallback, useEffect, useSyncExternalStore } from "react";
import { api } from "./api";

export type WorkbenchMode = {
  id: string;
  label: string;
  description?: string;
  pages: string[];
  monitor_focus: "curve" | "timeline";
  default_metric?: string;
  default_axis?: string;
};

export type ModeState = {
  current: string;
  modes: WorkbenchMode[];
};

export const DEFAULT_MODES: WorkbenchMode[] = [
  {
    id: "pretrain",
    label: "预训练",
    description: "长周期连续轨迹实验：聚焦 tokens/PPL 实时曲线、逐层诊断与 checkpoint 续跑",
    pages: ["home", "configure", "monitor", "history", "analysis"],
    monitor_focus: "curve",
    default_metric: "val_ppl",
    default_axis: "tokens",
  },
  {
    id: "posttrain",
    label: "后训练 / 矩阵",
    description: "极简三栏舰队模式：首页 + Matrix + 全舰队运行与队列监控",
    pages: ["home", "matrix", "monitor"],
    monitor_focus: "timeline",
    default_metric: "loss",
    default_axis: "step",
  },
];

const STORAGE_KEY = "workbench.mode.v2";

function readInitial(): ModeState {
  if (typeof localStorage !== "undefined") {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && Array.isArray(parsed.modes) && parsed.modes.length > 0 && typeof parsed.current === "string") {
          return parsed;
        }
      }
    } catch {}
  }
  return { current: "posttrain", modes: DEFAULT_MODES };
}

let state: ModeState = readInitial();
let hydrated = false;
const listeners = new Set<() => void>();

function notifyListeners() {
  listeners.forEach((fn) => fn());
}

function commit(next: ModeState) {
  state = next;
  if (typeof localStorage !== "undefined") {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    } catch {}
  }
  notifyListeners();
}

export function subscribeMode(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getModeState(): ModeState {
  return state;
}

export function useWorkbenchMode() {
  const snapshot = useSyncExternalStore(subscribeMode, getModeState, () => ({ current: "posttrain", modes: DEFAULT_MODES }));

  useEffect(() => {
    if (hydrated) return;
    hydrated = true;
    api<ModeState>("/api/workbench/mode", undefined, "GET", { background: true })
      .then((remote) => {
        if (remote && Array.isArray(remote.modes) && remote.modes.length > 0 && typeof remote.current === "string") {
          commit(remote);
        }
      })
      .catch(() => {});
  }, []);

  const switchMode = useCallback(async (modeId: string) => {
    if (!snapshot.modes.some((m) => m.id === modeId)) return;
    const optimistic: ModeState = { ...state, current: modeId };
    commit(optimistic);
    try {
      const saved = await api<ModeState>("/api/workbench/mode", { current: modeId }, "PUT", { background: true });
      if (saved && Array.isArray(saved.modes) && saved.modes.length > 0) {
        commit(saved);
      }
    } catch {}
  }, [snapshot.modes]);

  const saveModes = useCallback(async (next: ModeState) => {
    const saved = await api<ModeState>("/api/workbench/mode", next, "PUT");
    if (saved && Array.isArray(saved.modes) && saved.modes.length > 0) {
      commit(saved);
      return saved;
    }
    commit(next);
    return next;
  }, []);

  const activeMode = snapshot.modes.find((m) => m.id === snapshot.current) || snapshot.modes[0] || DEFAULT_MODES[1];
  return { mode: activeMode, currentId: activeMode.id, modes: snapshot.modes, switchMode, saveModes };
}
