import { useCallback, useEffect, useMemo, useState } from "react";
import { RefreshCw, Zap } from "lucide-react";
import { api } from "../../app/api";
import { Modal } from "../../app/ui";

export type ParallelStartRun = {
  id: string;
  display_name: string;
  matrix_label?: string;
  gpu_count?: number;
};

type FleetCard = {
  index: number;
  model: string;
  utilization: number | null;
  used: number | null;
  total: number | null;
  processes: number;
};

type FleetActiveRun = {
  id: string;
  display_name: string;
  matrix_label?: string;
  gpu_ids?: number[];
};

type FleetMachine = {
  name: string;
  label?: string;
  configured?: boolean;
  error: string | null;
  cards: FleetCard[];
  active_runs?: FleetActiveRun[];
};

type FleetResponse = {
  machines: FleetMachine[];
};

function freeMiB(card: FleetCard): number {
  if (card.total == null || card.used == null) return 0;
  return Math.max(0, card.total - card.used);
}

function gib(mib: number | null | undefined): string {
  if (mib == null) return "—";
  return (mib / 1024).toFixed(1);
}

function cardState(card: FleetCard, managedRuns: FleetActiveRun[]): "free" | "managed" | "external" {
  if (managedRuns.length > 0) return "managed";
  if (card.processes > 0 || (card.utilization ?? 0) > 0 || (card.used ?? 0) > 1024) return "external";
  return "free";
}

function recommendGpus(machine: FleetMachine | undefined, count: number): number[] {
  if (!machine || !machine.cards.length) return [];
  const runsByGpu = new Map<number, FleetActiveRun[]>();
  for (const r of machine.active_runs || []) {
    for (const gid of r.gpu_ids || []) {
      const list = runsByGpu.get(gid) || [];
      list.push(r);
      runsByGpu.set(gid, list);
    }
  }
  const scored = machine.cards.map((card) => {
    const state = cardState(card, runsByGpu.get(card.index) || []);
    const priority = state === "free" ? 0 : state === "managed" ? 1 : 2;
    return { index: card.index, priority, free: freeMiB(card) };
  });
  scored.sort((a, b) => a.priority - b.priority || b.free - a.free || a.index - b.index);
  return scored
    .filter((c) => c.priority < 2)
    .slice(0, count)
    .map((c) => c.index);
}

export function QueueParallelStartModal({
  sourceMachine,
  run,
  onClose,
  onStarted,
  notify,
}: {
  sourceMachine: string;
  run: ParallelStartRun;
  onClose: () => void;
  onStarted: () => Promise<void> | void;
  notify: (message: string) => void;
}) {
  const requiredGpus = Math.max(1, run.gpu_count || 1);
  const [machines, setMachines] = useState<FleetMachine[]>([]);
  const [loading, setLoading] = useState(true);
  const [targetMachine, setTargetMachine] = useState<string>(sourceMachine);
  const [selectedGpus, setSelectedGpus] = useState<number[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const loadFleet = useCallback(
    async (live: boolean) => {
      setLoading(true);
      try {
        const res = await api<FleetResponse>(`/api/fleet${live ? "" : "?cached=true"}`, undefined, undefined, {
          background: !live,
        });
        const list = (res.machines || []).filter((m) => m.configured !== false);
        setMachines(list);
        setSelectedGpus((prev) => {
          if (prev.length) return prev;
          const cur = list.find((m) => m.name === targetMachine) || list[0];
          return recommendGpus(cur, requiredGpus);
        });
      } catch (e) {
        if (live) setError((e as Error).message);
      } finally {
        setLoading(false);
      }
    },
    [requiredGpus, targetMachine],
  );

  useEffect(() => {
    void loadFleet(false).then(() => loadFleet(true));
  }, [loadFleet]);

  const currentMachine = useMemo(
    () => machines.find((m) => m.name === targetMachine),
    [machines, targetMachine],
  );

  const runsByGpu = useMemo(() => {
    const map = new Map<number, FleetActiveRun[]>();
    for (const r of currentMachine?.active_runs || []) {
      for (const gid of r.gpu_ids || []) {
        const list = map.get(gid) || [];
        list.push(r);
        map.set(gid, list);
      }
    }
    return map;
  }, [currentMachine]);

  const handleMachineChange = (next: string) => {
    setTargetMachine(next);
    setError("");
    const m = machines.find((x) => x.name === next);
    setSelectedGpus(recommendGpus(m, requiredGpus));
  };

  const toggleGpu = (idx: number) => {
    setSelectedGpus((prev) => {
      if (prev.includes(idx)) return prev.filter((x) => x !== idx);
      if (requiredGpus === 1) return [idx];
      if (prev.length >= requiredGpus) return [...prev.slice(1), idx];
      return [...prev, idx].sort((a, b) => a - b);
    });
  };

  const selectedStates = useMemo(
    () =>
      selectedGpus.map((idx) => {
        const card = currentMachine?.cards.find((c) => c.index === idx);
        return card ? cardState(card, runsByGpu.get(idx) || []) : "free";
      }),
    [selectedGpus, currentMachine, runsByGpu],
  );

  async function submit() {
    if (!targetMachine || selectedGpus.length !== requiredGpus || submitting) return;
    setSubmitting(true);
    setError("");
    try {
      const gpuLabel = selectedGpus.map((g) => `GPU ${g}`).join(", ");
      if (targetMachine === sourceMachine) {
        await api(
          `/api/queue/${encodeURIComponent(run.id)}/start`,
          { gpu_ids: selectedGpus },
          "POST",
          { machine: sourceMachine },
        );
        notify(`已在 ${targetMachine} ${gpuLabel} 启动：${run.matrix_label || run.display_name}`);
      } else {
        await api(
          "/api/fleet/queue/move",
          {
            source_machine: sourceMachine,
            target_machine: targetMachine,
            run_ids: [run.id],
            gpu_ids: selectedGpus,
          },
          "POST",
        );
        notify(`已迁移至 ${targetMachine} ${gpuLabel} 并行启动：${run.matrix_label || run.display_name}`);
      }
      await onStarted();
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  }

  const title = run.matrix_label || run.display_name || run.id;
  const crossMachine = targetMachine !== sourceMachine;

  return (
    <Modal title="指定 GPU 并行启动" close={() => !submitting && onClose()}>
      <p className="muted" style={{ marginTop: 0 }}>
        将排队实验 <strong>{title}</strong>（需 {requiredGpus} 卡）直接放到指定 GPU 上启动，支持在显存富余的已有任务卡上<strong>同卡并行</strong>，也支持跨机迁移后立即并行启动。
      </p>

      <div className="row" style={{ gap: 8, marginBottom: 12, alignItems: "flex-end" }}>
        <label style={{ display: "grid", gap: 6, flex: 1 }}>
          <span>目标服务器</span>
          <select
            aria-label="目标服务器"
            value={targetMachine}
            disabled={submitting || !machines.length}
            onChange={(e) => handleMachineChange(e.target.value)}
          >
            {machines.map((m) => {
              const label = m.label && m.label !== m.name ? `${m.name} · ${m.label}` : m.name;
              const suffix = m.name === sourceMachine ? "（当前服务器）" : "";
              const maxFree = m.cards.length ? Math.max(...m.cards.map(freeMiB)) : 0;
              return (
                <option key={m.name} value={m.name}>
                  {label}
                  {suffix}
                  {m.cards.length ? ` · 最大空闲 ${gib(maxFree)} GiB` : ""}
                </option>
              );
            })}
          </select>
        </label>
        <button
          type="button"
          className="subtle"
          disabled={loading || submitting}
          onClick={() => void loadFleet(true)}
          title="刷新各卡实时显存与利用率"
        >
          <RefreshCw size={13} />
          刷新卡况
        </button>
      </div>

      {currentMachine?.error && <p className="warning">读取 {targetMachine} 显卡信息失败：{currentMachine.error}</p>}

      <div style={{ marginBottom: 12 }}>
        <div className="row" style={{ justifyContent: "space-between", marginBottom: 6 }}>
          <span>
            选择 GPU（需选 {requiredGpus} 张，已选 {selectedGpus.length} 张）
          </span>
          {loading && <small className="muted">更新卡况中…</small>}
        </div>
        {!currentMachine?.cards?.length ? (
          <p className="muted" style={{ fontSize: 12 }}>
            {loading ? "正在加载显卡列表…" : "暂无可用显卡信息"}
          </p>
        ) : (
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fill, minmax(170px, 1fr))",
              gap: 8,
              maxHeight: 260,
              overflowY: "auto",
              padding: 2,
            }}
          >
            {currentMachine.cards.map((card) => {
              const managed = runsByGpu.get(card.index) || [];
              const state = cardState(card, managed);
              const selected = selectedGpus.includes(card.index);
              const free = freeMiB(card);
              const badgeText =
                state === "free" ? "空闲" : state === "managed" ? `运行 ${managed.length} 个 · 可并行` : "外部占用";
              const badgeColor =
                state === "free"
                  ? "var(--ok, #16a34a)"
                  : state === "managed"
                    ? "var(--accent, #2563eb)"
                    : "var(--warn, #d97706)";
              return (
                <button
                  key={card.index}
                  type="button"
                  disabled={submitting}
                  onClick={() => toggleGpu(card.index)}
                  style={{
                    textAlign: "left",
                    padding: "8px 10px",
                    borderRadius: 8,
                    border: selected ? "2px solid var(--accent, #2563eb)" : "1px solid var(--line)",
                    background: selected ? "rgba(37, 99, 235, 0.08)" : "var(--surface, transparent)",
                    display: "grid",
                    gap: 4,
                    cursor: submitting ? "default" : "pointer",
                    opacity: state === "external" && !selected ? 0.72 : 1,
                  }}
                >
                  <div className="row" style={{ justifyContent: "space-between", gap: 6 }}>
                    <strong>GPU {card.index}</strong>
                    <span style={{ fontSize: 11, color: badgeColor, fontWeight: 600 }}>{badgeText}</span>
                  </div>
                  <div style={{ fontSize: 12 }} className="muted">
                    剩 {gib(free)} / {gib(card.total)} GiB · {card.utilization ?? "—"}%
                  </div>
                  {managed.length > 0 && (
                    <div
                      style={{
                        fontSize: 11,
                        whiteSpace: "nowrap",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                      }}
                      className="muted"
                      title={managed.map((r) => r.matrix_label || r.display_name).join("；")}
                    >
                      {managed[0].matrix_label || managed[0].display_name}
                    </div>
                  )}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {selectedStates.includes("managed") && (
        <p className="muted" style={{ fontSize: 12, marginTop: 0 }}>
          已选卡上已有运行中实验，将直接<strong>同卡并行</strong>启动；请确认剩余显存足够避免 OOM。
        </p>
      )}
      {selectedStates.includes("external") && (
        <p className="warning" style={{ fontSize: 12, marginTop: 0 }}>
          注意：所选 GPU 存在外部进程占用，强行并跑可能导致显存冲突。
        </p>
      )}

      {error && <p className="warning">{error}</p>}

      <footer>
        <button type="button" disabled={submitting} onClick={onClose}>
          取消
        </button>
        <button
          type="button"
          className="primary"
          disabled={submitting || !targetMachine || selectedGpus.length !== requiredGpus}
          onClick={() => void submit()}
        >
          <Zap size={14} />
          {submitting
            ? "正在启动…"
            : crossMachine
              ? `迁移到 ${targetMachine} GPU ${selectedGpus.join(",")} 并行启动`
              : `在 GPU ${selectedGpus.join(",")} 并行启动`}
        </button>
      </footer>
    </Modal>
  );
}
