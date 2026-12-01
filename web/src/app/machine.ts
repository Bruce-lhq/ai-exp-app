import { useSyncExternalStore } from "react";

const SHARED_EXACT = new Set([
  "/api/machines",
  "/api/fleet",
  "/api/colab",
  "/api/workbench/mode",
  "/api/matrix",
]);
const SHARED_PREFIXES = ["/api/machines/", "/api/fleet/", "/api/colab/", "/api/matrix/", "/api/auto-heal/"];

function readUrlMachine(): string {
  if (typeof location === "undefined") return "";
  return new URLSearchParams(location.search).get("machine") || "";
}

let currentMachine = readUrlMachine();
const listeners = new Set<() => void>();

function emit() {
  listeners.forEach((listener) => listener());
}

if (typeof window !== "undefined") {
  window.addEventListener("popstate", () => {
    const next = readUrlMachine();
    if (next !== currentMachine) {
      currentMachine = next;
      emit();
    }
  });
}

export function getActiveMachine(): string {
  return currentMachine;
}

export function subscribeMachine(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useActiveMachine(): string {
  return useSyncExternalStore(subscribeMachine, getActiveMachine, () => "");
}

export function setActiveMachine(name: string, primaryName = "") {
  const normalized = name && name !== primaryName ? name : "";
  if (typeof location !== "undefined" && typeof history !== "undefined") {
    const url = new URL(location.href);
    if (normalized) url.searchParams.set("machine", normalized);
    else url.searchParams.delete("machine");
    if (url.href !== location.href) {
      history.replaceState(history.state, "", url);
    }
  }
  if (normalized !== currentMachine) {
    currentMachine = normalized;
    emit();
  }
}

export function isSharedPath(path: string): boolean {
  return SHARED_EXACT.has(path) || SHARED_PREFIXES.some((prefix) => path.startsWith(prefix));
}

export function machinePath(path: string): string {
  return currentMachine && !isSharedPath(path)
    ? `/api/machines/${encodeURIComponent(currentMachine)}${path}`
    : path;
}

export function runLocation(id: string, targetMachine?: string, primaryName = ""): string {
  const query = new URLSearchParams();
  const effective = targetMachine !== undefined
    ? (targetMachine && targetMachine !== primaryName ? targetMachine : "")
    : currentMachine;
  if (effective) query.set("machine", effective);
  query.set("run", id);
  return "?" + query.toString();
}

const key = (name: string) => (currentMachine ? `machine.${currentMachine}.${name}` : name);
export const machineStorage = {
  getItem: (name: string) => localStorage.getItem(key(name)),
  setItem: (name: string, value: string) => localStorage.setItem(key(name), value),
  removeItem: (name: string) => localStorage.removeItem(key(name)),
};
