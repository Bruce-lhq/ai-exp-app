import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { api } from "../../app/api";
import { getActiveMachine } from "../../app/machine";
import { catalogSeeds, type Catalog, type Filters } from "./projection";
import { submitTrial } from "./trialRequests";

type Recipe = { task: string; model: string; scale: string; param: string; split: "dev" | "test"; seeds: number[]; orders: string[]; lr?: number | null };
type Target = { machine: string; available: boolean; reason?: string; rows: Recipe[] };
export type TrialRow = { model: string; param?: string };
type Props = { catalog: Catalog; filters: Filters; row: TrialRow; close: () => void; notify: (text: string) => void };

const SINGLE_LR_RE = /^[+]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i;

function parseLearningRates(raw: string): { lrs: number[]; valid: boolean } {
  const trimmed = raw.trim();
  if (!trimmed) return { lrs: [], valid: false };
  const tokens = trimmed.split(/[\s,，;；]+/).filter(Boolean);
  if (!tokens.length) return { lrs: [], valid: false };
  const seen = new Set<number>();
  const lrs: number[] = [];
  for (const tok of tokens) {
    if (!SINGLE_LR_RE.test(tok)) return { lrs: [], valid: false };
    const value = Number(tok);
    if (!Number.isFinite(value) || value <= 0) return { lrs: [], valid: false };
    const canonical = Number(value.toPrecision(15));
    if (!seen.has(canonical)) {
      seen.add(canonical);
      lrs.push(canonical);
    }
  }
  return { lrs, valid: lrs.length > 0 };
}

export function TrialDialog({ catalog, filters, row, close, notify }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [targets, setTargets] = useState<Target[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [task, setTask] = useState(filters.task === "avg" ? "" : filters.task);
  const [seed, setSeed] = useState(filters.seed === "avg" ? "" : filters.seed);
  const [chosenOrder, setOrder] = useState("");
  const [chosenParam, setParam] = useState("");
  const [chosenMachine, setMachine] = useState(() => getActiveMachine() || new URLSearchParams(location.search).get("machine") || "");
  const [input, setInput] = useState("");
  const [fillAllTest, setFillAllTest] = useState(false);

  const descriptor = catalog.tasks.find(t => t.id === task);
  const order = chosenOrder || (filters.order === "avg" ? "" : descriptor?.orders[Number(filters.order) - 1] ?? "");
  const modelLabel = catalog.models.find(m => m.id === row.model)?.label ?? row.model;
  const splitSeeds = catalogSeeds(catalog, filters.split).map(String);

  const query = new URLSearchParams({ model: row.model, scale: filters.scale, split: filters.split });
  if (task) query.set("task", task);
  if (row.param) query.set("param", row.param);
  const path = "/api/matrix/targets?" + query.toString();

  useEffect(() => {
    dialog.current?.showModal();
    if (getActiveMachine() || new URLSearchParams(location.search).has("machine")) return;
    const controller = new AbortController();
    api<{ current: string }>("/api/machines", undefined, "GET", { signal: controller.signal, background: true })
      .then(value => { if (!controller.signal.aborted && value.current) setMachine(chosen => chosen || value.current); })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    setTargets([]);
    api<{ targets: Target[] }>(path, undefined, "GET", { signal: controller.signal, background: true })
      .then(value => { if (!controller.signal.aborted) setTargets(value.targets); })
      .catch(e => { if (!controller.signal.aborted) setError((e as Error).message); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [path, attempt]);

  const rowMatches = (r: Recipe) => r.task === task && r.model === row.model && r.scale === filters.scale
    && r.split === filters.split && (!row.param || r.param === row.param);
  const scoped = targets.filter(t => t.available).flatMap(t => t.rows.filter(rowMatches));
  const orders = [...new Set(scoped.filter(r => !seed || r.seeds.includes(Number(seed))).flatMap(r => r.orders))];
  const matches = (r: Recipe) => rowMatches(r) && (fillAllTest || (r.seeds.includes(Number(seed)) && r.orders.includes(order)));
  const params = [...new Set(targets.filter(t => t.available).flatMap(t => t.rows.filter(matches).map(r => r.param)))];
  const param = row.param ?? (params.includes(chosenParam) ? chosenParam : params.length === 1 ? params[0] : "");
  const recipesFor = (t: Target) => t.rows.filter(r => matches(r) && r.param === param);
  const eligible = targets.filter(t => t.available && recipesFor(t).length);
  const machine = eligible.some(t => t.machine === chosenMachine) ? chosenMachine : eligible.length === 1 ? eligible[0].machine : "";
  const selection = eligible.find(t => t.machine === machine);
  const selectionRecipes = selection ? recipesFor(selection) : [];
  const rates = [...new Set(selectionRecipes.flatMap(r => r.lr == null ? [] : [r.lr]))];
  const parsed = parseLearningRates(input);
  const validLR = parsed.valid;
  const locked = filters.split === "test" && rates.length > 0;
  const missingOrder = !fillAllTest && !!order && orders.length > 0 && !orders.includes(order);

  const fullMatrixPairs: { seed: number; order: string }[] = [];
  if (fillAllTest && selection) {
    const seenPairs = new Set<string>();
    for (const r of selectionRecipes) {
      for (const s of r.seeds) {
        for (const ord of r.orders) {
          const k = `${s}:${ord}`;
          if (!seenPairs.has(k)) {
            seenPairs.add(k);
            fullMatrixPairs.push({ seed: s, order: ord });
          }
        }
      }
    }
  }

  const nextAction = !task ? "请选择实验任务。"
    : (!fillAllTest && !seed) ? "请选择实验 Seed。"
    : (!fillAllTest && !order) ? "请选择一个具体的任务顺序。"
    : missingOrder ? "当前顺序没有已登记的配方。可选顺序为 " + orders.join("、") + "。"
    : !scoped.length ? (filters.split === "test" ? "当前配置还没有已锁定学习率的测试配方。" : "当前任务、模型和参数量没有已登记的调参配方。")
    : !params.length ? "当前 Seed 和顺序组合没有已登记的配方。"
    : !param ? "请选择参数配置。"
    : !machine ? "请选择运行设备。"
    : !input.trim() ? "请输入学习率（支持逗号分隔批量输入，例如 1e-4, 3e-4）。" : "";

  const valid = !loading && !error && !!selection && validLR
    && (filters.split === "dev" || parsed.lrs.every(lr => rates.includes(lr)))
    && (!fillAllTest || fullMatrixPairs.length > 0);

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!valid) return;
    try {
      const pairs = fillAllTest ? fullMatrixPairs : [{ seed: Number(seed), order }];
      let added = 0;
      let reused = 0;
      for (const pair of pairs) {
        for (const lr of parsed.lrs) {
          const title = [modelLabel, descriptor?.label, filters.scale, param, filters.split, pair.order, "seed " + pair.seed, "lr " + lr].join(" · ");
          const ticket = submitTrial({
            machine, task, model: row.model, scale: filters.scale, param,
            split: filters.split, seed: pair.seed, order: pair.order, lr,
          }, title);
          if (ticket.reused) reused++;
          else added++;
        }
      }
      if (pairs.length === 1 && parsed.lrs.length === 1) {
        notify(reused ? "此实验已有提交记录，已沿用原请求。" : "已登记学习率实验，可在顶部「实验提交」查看进度。");
      } else {
        notify(`已批量登记 ${added} 个实验${reused ? `（${reused} 个沿用已有请求）` : ""}，可在顶部「实验提交」查看进度。`);
      }
      close();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const options = (ids: string[]) => ids.map(id => <option key={id} value={id}>{id}</option>);

  return (
    <dialog className="matrix-detail matrix-submit-dialog" ref={dialog} aria-labelledby="matrix-trial-title" onClose={close}>
      <header>
        <h2 id="matrix-trial-title">添加学习率实验</h2>
        <button className="icon" aria-label="关闭添加实验" onClick={close}><X size={18} /></button>
      </header>
      <p className="matrix-trial-context">{modelLabel} · {filters.scale} · {filters.split}</p>
      <form onSubmit={submit}>
        <div className="matrix-trial-fields">
          <label>
            任务
            <select
              aria-label="实验任务"
              value={task}
              disabled={filters.task !== "avg"}
              onChange={e => { setTask(e.target.value); setOrder(""); setParam(""); setMachine(""); }}
            >
              <option value="" disabled>选择具体任务</option>
              {catalog.tasks.map(t => <option key={t.id} value={t.id}>{t.label}</option>)}
            </select>
          </label>
          <label>
            顺序
            <select
              aria-label="实验顺序"
              value={fillAllTest ? "" : order}
              disabled={fillAllTest || !task || (!!order && (descriptor?.orders.length ?? 0) < 2)}
              onChange={e => setOrder(e.target.value)}
            >
              <option value="" disabled>{fillAllTest ? "全部已登记顺序" : "选择任务顺序"}</option>
              {(descriptor?.orders ?? []).map(value => (
                <option key={value} value={value} disabled={orders.length > 0 && !orders.includes(value)}>{value}</option>
              ))}
            </select>
          </label>
          <label>
            Seed
            <select
              aria-label="实验 Seed"
              value={fillAllTest ? "" : seed}
              disabled={fillAllTest || (filters.split === "dev" && splitSeeds.length <= 1)}
              onChange={e => setSeed(e.target.value)}
            >
              <option value="" disabled>{fillAllTest ? "全部已登记 Seed" : "选择具体 Seed"}</option>
              {options(splitSeeds)}
            </select>
          </label>
          <label>
            参数配置
            <select
              aria-label="实验参数配置"
              value={param}
              disabled={!!row.param || !params.length}
              onChange={e => { setParam(e.target.value); setMachine(""); }}
            >
              <option value="" disabled>{loading ? "读取中…" : "选择参数配置"}</option>
              {options(row.param ? [row.param] : params)}
            </select>
          </label>
        </div>

        {filters.split === "test" && task && (
          <label className="check" style={{ flexDirection: "row", alignItems: "center" }}>
            <input
              type="checkbox"
              checked={fillAllTest}
              onChange={e => setFillAllTest(e.target.checked)}
            />
            一键补齐该设备支持的全部测试 Seed 与顺序组合{fillAllTest && fullMatrixPairs.length > 0 ? `（共 ${fullMatrixPairs.length} 项）` : ""}
          </label>
        )}

        <label className="matrix-trial-rate">
          学习率（可逗号分隔批量输入）
          <input
            aria-label="自定义学习率"
            type="text"
            autoFocus
            inputMode="decimal"
            placeholder="例如 3e-4 或 1e-4, 3e-4, 1e-3"
            value={input}
            onChange={e => setInput(e.target.value)}
          />
        </label>
        {input && !validLR && <p className="matrix-form-error">请输入大于零的有限数值（多个值请用逗号分隔）。</p>}
        {parsed.lrs.length > 1 && <p className="matrix-trial-context">将依次加入队列：{parsed.lrs.join("、")}（共 {parsed.lrs.length} 个候选）</p>}
        {filters.split === "test" && selection && !locked && <p className="matrix-form-error">此测试配方尚未锁定学习率。</p>}
        {locked && (
          <p className="matrix-trial-context">
            此测试配方已锁定学习率 {rates.join("、")}。{" "}
            {rates.length === 1 && input.trim() !== String(rates[0]) && (
              <button type="button" className="subtle" style={{ minHeight: 24, padding: "2px 8px" }} onClick={() => setInput(String(rates[0]))}>
                填入 {rates[0]}
              </button>
            )}
          </p>
        )}
        <fieldset className="matrix-machines">
          <legend>运行设备</legend>
          {loading && <p role="status">读取可用设备…</p>}
          {!loading && !error && !targets.length && <p>还没有登记可运行此实验的设备。</p>}
          {targets.map(t => {
            const enabled = eligible.includes(t);
            const reason = t.reason || (missingOrder ? "此顺序没有已登记的配方" : !task || ((!seed || !order) && !fillAllTest) || !param ? "请先选定具体配置" : "此设备没有匹配的实验配方");
            return (
              <label key={t.machine} className={!enabled ? "unavailable" : ""}>
                <input
                  type="radio"
                  name="matrix-device"
                  aria-label={t.machine}
                  value={t.machine}
                  checked={machine === t.machine}
                  disabled={!enabled}
                  onChange={() => setMachine(t.machine)}
                />
                <span>
                  {t.machine}
                  {!enabled && <small>{reason}</small>}
                </span>
              </label>
            );
          })}
        </fieldset>
        {!loading && !error && nextAction && <p className="matrix-trial-context" role="status">{nextAction}</p>}
        {error && (
          <p className="matrix-form-error" role="alert">
            {error}{" "}
            <button type="button" onClick={() => setAttempt(n => n + 1)}>重新读取</button>
          </p>
        )}
        <footer>
          <button type="button" onClick={close}>取消</button>
          <button type="submit" className="primary" disabled={!valid}>加入队列</button>
        </footer>
      </form>
    </dialog>
  );
}
