import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { setActiveMachine, useActiveMachine } from "./machine";

export type MachineChoiceResponse = {
  current: string;
  primary?: string;
  names: string[];
  items?: { name: string; label?: string; note?: string; is_primary?: boolean; configured?: boolean }[];
};

export function MachineControls({
  notify,
  hideSelector = false,
}: {
  notify: (message: string) => void;
  matrixOpen?: boolean;
  hideSelector?: boolean;
}) {
  const activeUrlMachine = useActiveMachine();
  const [machines, setMachines] = useState<MachineChoiceResponse>({ current: "", primary: "", names: [] });
  const [smiTarget, setSmiTarget] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);

  const loadMachines = useCallback(() => {
    api<MachineChoiceResponse>("/api/machines", undefined, "GET", { background: true })
      .then((res) => {
        if (res && Array.isArray(res.names)) setMachines(res);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    loadMachines();
    window.addEventListener("machines-updated", loadMachines);
    return () => window.removeEventListener("machines-updated", loadMachines);
  }, [loadMachines]);

  const primaryName = machines.primary || machines.current;
  const selected = activeUrlMachine || primaryName;
  const effectiveSmiTarget = smiTarget || selected;

  async function refresh(targetMachine?: string) {
    const target = targetMachine ?? effectiveSmiTarget;
    setBusy(true);
    try {
      const opts = target && target !== primaryName ? { machine: target } : target ? { machine: "" } : {};
      const result = await api<{ output: string }>("/api/monitor/smi", {}, "POST", opts);
      setStatus(result.output);
    } catch (error) {
      setStatus((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      {!hideSelector && machines.names.length > 1 && (
        <select
          aria-label="当前机器"
          value={selected}
          onChange={(event) => {
            const name = event.target.value;
            if (!machines.names.includes(name)) return notify("未知机器");
            setActiveMachine(name, primaryName);
          }}
        >
          {machines.names.map((name) => {
            const meta = machines.items?.find((item) => item.name === name);
            const text = meta?.label && meta.label !== name ? `${name} · ${meta.label}` : name;
            return (
              <option key={name} value={name}>
                {text}
              </option>
            );
          })}
        </select>
      )}
      <button
        onClick={() => {
          const initialTarget = selected || machines.names[0] || "";
          setSmiTarget(initialTarget);
          dialog.current?.showModal();
          void refresh(initialTarget);
        }}
      >
        nvidia-smi
      </button>
      <dialog ref={dialog} style={{ maxWidth: "95vw", maxHeight: "85vh" }}>
        <div className="row" style={{ justifyContent: "space-between", marginBottom: 10 }}>
          <h3>{effectiveSmiTarget || "当前主机"} GPU 状态</h3>
          {machines.names.length > 1 && (
            <select
              aria-label="查看哪台机器的 nvidia-smi"
              value={effectiveSmiTarget}
              onChange={(e) => {
                setSmiTarget(e.target.value);
                void refresh(e.target.value);
              }}
            >
              {machines.names.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          )}
        </div>
        <pre style={{ overflow: "auto", maxHeight: "60vh" }}>{busy ? "正在读取…" : status}</pre>
        <button disabled={busy} onClick={() => void refresh()}>
          刷新
        </button>{" "}
        <button onClick={() => dialog.current?.close()}>关闭</button>
      </dialog>
    </>
  );
}
