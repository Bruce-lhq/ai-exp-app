import { useRef, useState } from "react";
import { api } from "../../app/api";
import type { Activity } from "./projection";

type Draft = { display_name: string; parameters: { training: Record<string, unknown> } };
type QueueRun = Draft & { id: string; status: string; edit?: { owner: string; token: string; revision: number; draft: Draft } };
type Action = "rate" | "first" | "last" | "remove";

const DEFAULT_FIELD_MAP: Record<string, string> = {
  task: "benchmark",
  model: "method",
  scale: "scale",
  param: "param",
  split: "split",
  order: "order",
  seed: "seed",
  lr: "lr",
};

function matches(run: Draft, a: Activity, fieldMap: Record<string, string>) {
  const t = run.parameters?.training;
  if (!t) return false;
  return (
    t[fieldMap.task] === a.task &&
    t[fieldMap.model] === a.model &&
    t[fieldMap.scale] === a.scale &&
    t[fieldMap.param] === a.param &&
    t[fieldMap.seed] === a.seed &&
    t[fieldMap.order] === a.order &&
    t[fieldMap.split] === a.split &&
    t[fieldMap.lr] === a.lr
  );
}

export function QueuedActions({ activity: a, notify }: { activity: Activity; notify: (s: string) => void }) {
  const [rate, setRate] = useState(String(a.lr ?? ""));
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const pending = useRef(false);
  if (a.lane !== undefined || a.slot || !a.lr) return <small>组内候选随整组实验调度。</small>;

  async function apply(action: Action) {
    if (pending.current) return;
    if (action === "remove" && !window.confirm("从 " + a.machine + " 的等待队列移除 " + a.model + " · " + a.task + " · LR " + a.lr + "？")) return;
    pending.current = true;
    setBusy(true);
    setMessage("");
    try {
      const [{ names }, targetsRes] = await Promise.all([
        api<{ names: string[] }>("/api/machines", undefined, "GET", { background: true }),
        api<{ targets?: { machine: string; field_map?: Record<string, string> }[] }>("/api/matrix/targets", undefined, "GET", { background: true }).catch(() => ({ targets: [] })),
      ]);
      if (names.length && !names.includes(a.machine)) throw new Error("此设备已移出工作台。");
      const customMap = targetsRes.targets?.find((t) => t.machine === a.machine)?.field_map;
      const fieldMap = { ...DEFAULT_FIELD_MAP, ...(customMap || {}) };
      const opts = { background: true, machine: names.length ? a.machine : "" };
      const path = "/api/queue/" + encodeURIComponent(a.run_id);
      const queue = await api<{ runs: QueueRun[]; revision: number }>("/api/queue", undefined, "GET", opts);
      const run = queue.runs.find((r) => r.id === a.run_id);
      if (!run || run.status !== "queued" || !matches(run, a, fieldMap)) throw new Error("队列中的实验或学习率已变化，请刷新矩阵。");
      if (run.edit) throw new Error("这条实验正在编辑中。");
      if (action === "rate") {
        const lr = Number(rate);
        if (!Number.isFinite(lr) || lr <= 0) throw new Error("请输入大于零的学习率。");
        const owner = "matrix-" + crypto.randomUUID();
        try {
          const current = await api<QueueRun>(path + "/edit", { owner }, "POST", opts);
          const edit = current.edit;
          if (!edit || edit.owner !== owner || !matches(edit.draft, a, fieldMap)) throw new Error("实验配置已变化。");
          const draft = edit.draft;
          const oldName = a.model + " · " + a.task + " · ";
          if (draft.display_name.startsWith(oldName) && Number(draft.display_name.slice(oldName.length)) === a.lr) {
            draft.display_name = oldName + String(lr);
          } else if (/\blr=[^\s·]+/.test(draft.display_name)) {
            draft.display_name = draft.display_name.replace(/\blr=[^\s·]+/, "lr=" + Number(lr.toPrecision(4)).toExponential().replace(/e([+-])0+/, "e$1"));
          }
          draft.parameters.training[fieldMap.lr] = lr;
          await api(path + "/edit/save", { owner, token: edit.token, revision: edit.revision, draft }, "POST", opts);
        } catch (err) {
          await api(path + "/edit", { owner }, "DELETE", opts).catch(() => {});
          throw err;
        }
        setEditing(false);
      } else if (action === "remove") {
        await api(path, undefined, "DELETE", opts);
      } else {
        const rest = queue.runs.map((r) => r.id).filter((id) => id !== a.run_id);
        await api("/api/queue/order", { revision: queue.revision, run_ids: action === "first" ? [a.run_id, ...rest] : [...rest, a.run_id] }, "PUT", opts);
      }
      const status = { rate: "已保存学习率 " + rate, first: "已移到队首", last: "已移到队尾", remove: "已移出队列" }[action];
      setMessage(status);
      notify(a.machine + " · " + status);
      window.dispatchEvent(new Event("matrix-trial-updated"));
    } catch (err) {
      setMessage((err as Error).message);
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return (
    <div className="matrix-queue-actions">
      <div>
        {a.split === "dev" && (
          <button disabled={busy} onClick={() => setEditing((v) => !v)}>
            改学习率
          </button>
        )}
        <button disabled={busy} onClick={() => void apply("first")}>
          移到队首
        </button>
        <button disabled={busy} onClick={() => void apply("last")}>
          移到队尾
        </button>
        <button disabled={busy} onClick={() => void apply("remove")}>
          移出队列
        </button>
      </div>
      {editing && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void apply("rate");
          }}
        >
          <input aria-label="新学习率" type="number" step="any" required value={rate} onChange={(e) => setRate(e.target.value)} />
          <button disabled={busy || !(Number(rate) > 0) || Number(rate) === a.lr}>保存学习率</button>
        </form>
      )}
      {(busy || message) && <small role="status">{busy ? "正在更新队列…" : message}</small>}
    </div>
  );
}
