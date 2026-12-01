import { useMemo, useState } from "react";
import { ArrowRightLeft } from "lucide-react";
import { api } from "../../app/api";
import { Modal } from "../../app/ui";

export type MovableQueueRun = {
  id: string;
  display_name: string;
  matrix_label?: string;
  gpu_count?: number;
  edit?: { owner: string } | null;
};

export type TargetMachineOption = {
  name: string;
  label?: string;
  running_count?: number;
  queued_count?: number;
};

export type QueueMoveResponse = {
  source_machine: string;
  target_machine: string;
  position: "tail" | "head";
  moved: Array<{
    source_run_id: string;
    target_run_id: string;
    display_name: string;
    project_id: string;
    status: string;
  }>;
  failed: Array<{
    source_run_id: string;
    status_code: number;
    error: string;
  }>;
  count: number;
};

function defaultTarget(options: TargetMachineOption[]): string {
  if (!options.length) return "";
  const sorted = [...options].sort((a, b) => {
    const qa = a.queued_count ?? Number.MAX_SAFE_INTEGER;
    const qb = b.queued_count ?? Number.MAX_SAFE_INTEGER;
    if (qa !== qb) return qa - qb;
    const ra = a.running_count ?? Number.MAX_SAFE_INTEGER;
    const rb = b.running_count ?? Number.MAX_SAFE_INTEGER;
    return ra - rb;
  });
  return sorted[0].name;
}

export function QueueMoveModal({
  sourceMachine,
  runs,
  initialSelectedIds,
  targetMachines,
  onClose,
  onMoved,
  notify,
}: {
  sourceMachine: string;
  runs: MovableQueueRun[];
  initialSelectedIds: string[];
  targetMachines: TargetMachineOption[];
  onClose: () => void;
  onMoved: (result: QueueMoveResponse) => Promise<void> | void;
  notify: (message: string) => void;
}) {
  const movableRuns = useMemo(() => runs.filter((r) => !r.edit), [runs]);
  const [selectedIds, setSelectedIds] = useState<string[]>(() => {
    const allowed = new Set(movableRuns.map((r) => r.id));
    const filtered = initialSelectedIds.filter((id) => allowed.has(id));
    return filtered.length ? filtered : movableRuns.slice(0, 1).map((r) => r.id);
  });
  const [targetMachine, setTargetMachine] = useState<string>(() => defaultTarget(targetMachines));
  const [placeAtHead, setPlaceAtHead] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const orderedSelected = useMemo(() => {
    const picked = new Set(selectedIds);
    return runs.filter((r) => picked.has(r.id) && !r.edit).map((r) => r.id);
  }, [runs, selectedIds]);

  const toggleRun = (id: string) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  async function submit() {
    if (!targetMachine || !orderedSelected.length || submitting) return;
    setSubmitting(true);
    setError("");
    try {
      const res = await api<QueueMoveResponse>(
        "/api/fleet/queue/move",
        {
          source_machine: sourceMachine,
          target_machine: targetMachine,
          run_ids: orderedSelected,
          position: placeAtHead ? "head" : "tail",
        },
        "POST",
      );
      await onMoved(res);
      const failNote = res.failed?.length ? `（另有 ${res.failed.length} 个未迁移：${res.failed[0].error}）` : "";
      notify(`已将 ${res.count} 个排队实验从 ${sourceMachine} 换卡到 ${targetMachine}${failNote}`);
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Modal title={`队列换卡 · ${sourceMachine}`} close={() => !submitting && onClose()}>
      <p className="muted" style={{ marginTop: 0 }}>
        将等待队列中的实验从 <strong>{sourceMachine}</strong> 移出，并在目标服务器的等待队列中重新排队。
      </p>
      <label style={{ display: "grid", gap: 6, marginBottom: 12 }}>
        <span>目标服务器</span>
        <select
          aria-label="目标服务器"
          value={targetMachine}
          disabled={submitting || !targetMachines.length}
          onChange={(e) => setTargetMachine(e.target.value)}
        >
          {targetMachines.map((m) => {
            const counts =
              m.running_count !== undefined && m.queued_count !== undefined
                ? `（${m.running_count} 运行 · ${m.queued_count} 排队）`
                : "";
            const label = m.label && m.label !== m.name ? `${m.name} · ${m.label}` : m.name;
            return (
              <option key={m.name} value={m.name}>
                {label}
                {counts}
              </option>
            );
          })}
        </select>
      </label>

      <div style={{ marginBottom: 12 }}>
        <div className="row" style={{ justifyContent: "space-between", marginBottom: 6 }}>
          <span>
            选择要换卡的实验（已选 {orderedSelected.length} / {movableRuns.length}）
          </span>
          {movableRuns.length > 1 && (
            <button
              type="button"
              className="subtle"
              disabled={submitting}
              onClick={() =>
                setSelectedIds(
                  orderedSelected.length === movableRuns.length ? [] : movableRuns.map((r) => r.id),
                )
              }
            >
              {orderedSelected.length === movableRuns.length ? "取消全选" : "全选"}
            </button>
          )}
        </div>
        <div
          style={{
            maxHeight: 220,
            overflowY: "auto",
            border: "1px solid var(--line)",
            borderRadius: 8,
            padding: "6px 10px",
            display: "grid",
            gap: 6,
          }}
        >
          {runs.map((r, idx) => {
            const title = r.matrix_label || r.display_name || r.id;
            const locked = !!r.edit;
            return (
              <label key={r.id} className="check" style={{ opacity: locked ? 0.55 : 1 }}>
                <input
                  type="checkbox"
                  disabled={locked || submitting}
                  checked={!locked && selectedIds.includes(r.id)}
                  onChange={() => toggleRun(r.id)}
                />
                <span style={{ flex: 1, minWidth: 0, overflowWrap: "anywhere" }}>
                  #{idx + 1} {title}
                  {r.gpu_count ? ` (${r.gpu_count} GPU)` : ""}
                  {locked ? " · 编辑中不可换卡" : ""}
                </span>
              </label>
            );
          })}
        </div>
      </div>

      <label className="check" style={{ marginBottom: 10 }}>
        <input
          type="checkbox"
          disabled={submitting}
          checked={placeAtHead}
          onChange={(e) => setPlaceAtHead(e.target.checked)}
        />
        放到目标队列首位（优先启动）
      </label>

      {error && <p className="warning">{error}</p>}

      <footer>
        <button type="button" disabled={submitting} onClick={onClose}>
          取消
        </button>
        <button
          type="button"
          className="primary"
          disabled={submitting || !targetMachine || !orderedSelected.length}
          onClick={() => void submit()}
        >
          <ArrowRightLeft size={14} />
          {submitting ? "正在换卡…" : `确认换卡 (${orderedSelected.length})`}
        </button>
      </footer>
    </Modal>
  );
}
