import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ArrowDownWideNarrow, ArrowUpNarrowWide, ArrowUpRight, ChevronDown, Grid2X2, Plus, RefreshCw, X } from "lucide-react";
import { api } from "../../app/api";
import { subscribeMachine } from "../../app/machine";
import {
  activityLabel,
  catalogBaseModels,
  catalogMetrics,
  catalogSeeds,
  DEFAULT_BASE_MODEL,
  initialFilters,
  orderCount,
  projectMatrix,
  type Catalog,
  type Filters,
  type Metric,
  type Recipe,
  type Star,
} from "./projection";
import { QueuedActions } from "./QueuedActions";
import { TrialDialog, type TrialRow } from "./TrialDialog";
import { readSnapshot, recentSnapshot, saveSnapshot, usableCatalog, validTimestamp, type Snapshot } from "./matrixCache";
import { subscribeTickets, ticketSnapshot } from "./trialRequests";
import "./matrix.css";

const axisLabels = { task: "任务", metric: "指标", seed: "Seed", order: "顺序", lr: "学习率", model: "模型", param: "参数配置" };
const avg = { id: "avg", label: "avg" };
type Choice = { id: string; label: string };
type Cell = ReturnType<typeof projectMatrix>["rows"][number]["cells"][number];
const options = (values: string[]) => values.map(id => ({ id, label: id }));
const formatLR = (value: number) => Number(value.toPrecision(4)).toExponential();

let savedMatrixSelection: Filters | null = null;

function Select({ label, value, choices, change, expanded = false }: {
  label: string; value: string; choices: Choice[]; change: (value: string) => void; expanded?: boolean;
}) {
  return <label className="matrix-field">
    <span>{label}</span>
    <select aria-label={label} value={expanded ? "" : value} disabled={expanded} onChange={event => change(event.target.value)}>
      {expanded ? <option value="">在横轴展开</option> : choices.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
    </select>
  </label>;
}

function activeSummary(cell: Cell, lrAxis: boolean) {
  const active = cell.activity?.filter(a => a.status === "running" || a.status === "queued" || a.status === "submitting") ?? [];
  if (!active.length) return;
  const first = active[0];
  const status = activityLabel(first);
  const rate = first.lr === undefined ? "LR 待确认" : lrAxis && cell.lr === first.lr ? "" : formatLR(first.lr);
  const text = status + (rate ? " · " + rate : "") + (active.length > 1 ? " +" + (active.length - 1) : "");
  return { status, text };
}

function Score({ cell, lrAxis = false }: { cell: Cell; lrAxis?: boolean }) {
  const active = activeSummary(cell, lrAxis);
  return <span className="matrix-score-stack">
    {cell.value !== null ? <span>{cell.value.toFixed(2)}{cell.sd !== undefined && <small> ± {cell.sd.toFixed(2)}</small>}</span>
      : cell.status !== active?.status && <span className="matrix-cell-status" data-status={cell.status}>{cell.status || "—"}</span>}
    {active && <span className="matrix-cell-status matrix-active-trial" data-status={active.status}>{active.text}</span>}
  </span>;
}

type Notice = { notify: (text: string) => void; onOpenRun?: (machine: string, runId: string) => void };
type ProjectedRow = ReturnType<typeof projectMatrix>["rows"][number];
const selectionName = (recipe?: Recipe) => recipe?.selection ? ({ manual: "手选", locked: "已锁定", closed: "调参已收口" }[recipe.selection]) : recipe ? "项目发布" : "尚未选定";

function MatrixView({ catalog, notify, reload, onOpenRun }: { catalog: Catalog; reload: (choice: Star) => Promise<void> } & Notice) {
  const [add, setAdd] = useState<TrialRow | null>(null);
  const [selection, setSelection] = useState<Filters>(() => savedMatrixSelection ?? initialFilters(catalog));
  const savingStars = useRef(new Set<string>());
  const [pendingStars, setPendingStars] = useState<string[]>([]);

  const baseModels = catalogBaseModels(catalog);
  const filters = { ...selection };
  if (!filters.baseModel || !baseModels.some(bm => bm.id === filters.baseModel)) filters.baseModel = baseModels[0].id;
  const activeBaseModelObj = baseModels.find(bm => bm.id === filters.baseModel);
  if (!catalog.scales.includes(filters.scale)) filters.scale = catalog.scales[0];
  if (!catalog.tasks.some(task => task.id === filters.task)) filters.task = "avg";
  if (!catalog.models.some(model => model.id === filters.model)) filters.model = filters.y === "param" ? catalog.models[0].id : "all";
  const visibleMetrics = catalogMetrics(catalog, filters.split);
  const splitSeeds = catalogSeeds(catalog, filters.split).map(String);
  if (!visibleMetrics.includes(filters.metric)) filters.metric = visibleMetrics[0] ?? "AA";
  if (!(filters.seed === "avg" && splitSeeds.length > 1) && !splitSeeds.includes(filters.seed)) {
    filters.seed = splitSeeds[0] ?? "42";
  }

  const result = projectMatrix(catalog, filters);
  const [detail, setDetail] = useState<{ title: string; row: string; column: string; lr?: number } | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (detail) dialog.current?.showModal();
  }, [detail]);

  const isLR = filters.x === "lr";
  const detailRow = detail && result.rows.find(row => row.key === detail.row);
  const detailCell = detailRow && (isLR
    ? detailRow.cells.find(cell => cell.lr === detail.lr)
    : detailRow.cells[result.columns.findIndex(col => col.key === detail.column)]);

  const orderTask = filters.x === "task" ? "avg" : filters.task;
  const totalOrders = orderCount(catalog, orderTask);
  const task = catalog.tasks.find(item => item.id === orderTask);
  const orders = Array.from({ length: totalOrders }, (_, index) => {
    const name = task?.orders[index];
    const label = index === 0 ? "正序" : "顺序 " + (index + 1);
    return { id: String(index + 1), label: name && name !== String(index + 1) ? label + " · " + name : label };
  });
  const rankChoices = result.columns.map(col => ({ id: col.key, label: col.label }));
  const rank = rankChoices.some(c => c.id === filters.rank) ? filters.rank : "default";
  const sortDescription = result.columns.find(col => col.key === result.rankKey)?.label;
  const cells = result.rows.flatMap(row => row.cells);
  const count = cells.filter(cell => cell.value !== null).length;

  const update = (patch: Partial<Filters>) => {
    const next = { ...filters, ...patch };
    const nextMetrics = catalogMetrics(catalog, next.split);
    const nextSeeds = catalogSeeds(catalog, next.split).map(String);
    if (!nextMetrics.includes(next.metric)) next.metric = nextMetrics[0] ?? "AA";
    if (!(next.seed === "avg" && nextSeeds.length > 1) && !nextSeeds.includes(next.seed)) {
      next.seed = nextSeeds[0] ?? "42";
    }
    if (patch.x && patch.x !== filters.x) {
      next.rank = "default";
      if (patch.x === "lr" && next.task === "avg") {
        const scored = catalog.tasks.find(task => projectMatrix(catalog, { ...next, task: task.id }).rows
          .some(row => row.cells.some(cell => cell.value !== null)));
        next.task = (scored ?? catalog.tasks[0]).id;
      }
    }
    if (next.y === "param" && next.model === "all") next.model = catalog.models[0].id;
    if (next.order !== "avg" && Number(next.order) > orderCount(catalog, next.x === "task" ? "avg" : next.task)) next.order = "1";
    savedMatrixSelection = next;
    setSelection(next);
  };

  const scoreButton = (row: ProjectedRow, column: string, label: string, cell: Cell) => {
    const active = activeSummary(cell, isLR);
    const value = cell.value !== null ? cell.value.toFixed(2) : cell.status === active?.status ? undefined : cell.status;
    const name = [row.label + " · " + label, value, active?.text, "查看详情"].filter(Boolean).join("，");
    return <button className="matrix-score" onClick={() => setDetail({ title: row.label + " · " + label, row: row.key, column, lr: cell.lr })}
      aria-label={name} title={cell.value === null ? cell.reason || "暂无结果" : "查看分数与来源"}>
      {isLR && cell.lr !== undefined && <span className="matrix-lr">{formatLR(cell.lr)}</span>}
      <span><Score cell={cell} lrAxis={isLR} /></span>
    </button>;
  };

  const chosen = (row: ProjectedRow) => row.recipes.find(d => d.task === filters.task);
  const activeBase = filters.baseModel ?? DEFAULT_BASE_MODEL;
  const candidateKey = (r: Star) => JSON.stringify([r.base_model || DEFAULT_BASE_MODEL, r.task, r.model, r.scale, r.param, r.lr]);
  const primaryDevMetric = catalogMetrics(catalog, "dev")[0] ?? "AA";
  const devScores = new Set(catalog.records.filter(r => r.split === "dev" && Number.isFinite(r.metrics[primaryDevMetric])).map(candidateKey));
  const devCandidates = new Set([...devScores, ...(catalog.activity ?? []).flatMap(a =>
    a.split === "dev" && !a.local && a.lr !== undefined ? [candidateKey({ ...a, lr: a.lr })] : [])]);

  const starButton = (row: ProjectedRow, lr: number) => {
    const address = [activeBase, filters.task, row.model, filters.scale, row.starParam];
    const key = JSON.stringify(address);
    const selected = !!catalog.stars?.some(s => (s.base_model || DEFAULT_BASE_MODEL) === activeBase && s.task === filters.task && s.model === row.model && s.scale === filters.scale && s.param === row.starParam && s.lr === lr);
    const reason = filters.task === "avg" ? "请选择具体任务后再手选学习率。" : !row.starParam ? "请先选择具体参数配置。"
      : !selected && !devCandidates.has(JSON.stringify([...address, lr])) ? "此配置尚未登记相应的 dev 候选学习率。" : "";
    const star = async () => {
      if (reason) { notify(reason); return; }
      if (savingStars.current.has(key)) return;
      savingStars.current.add(key); setPendingStars([...savingStars.current]);
      const body: Star = {
        ...(activeBase !== DEFAULT_BASE_MODEL || catalog.base_models?.length ? { base_model: activeBase } : {}),
        task: filters.task, model: row.model, scale: filters.scale, param: row.starParam!, lr,
      };
      try {
        await api("/api/matrix/stars", body, selected ? "DELETE" : "PUT", { background: true, timeoutMs: 20_000 });
        await reload(body);
        notify(selected ? "已取消手选学习率。" : "已手选 " + formatLR(lr) + " 用于默认展示。" + (devScores.has(candidateKey(body)) ? "" : `此候选尚无 dev ${primaryDevMetric} 分数。`));
      } catch (err) { notify("学习率选择未确认。" + (err as Error).message); }
      finally { savingStars.current.delete(key); setPendingStars([...savingStars.current]); }
    };
    const action = selected ? "取消手选" : "手选为最优学习率";
    return <button className="matrix-star" type="button" aria-label={row.label + " · " + formatLR(lr) + " · " + action}
      aria-pressed={selected} aria-disabled={!!reason || pendingStars.includes(key)} title={reason || action}
      onClick={() => void star()}>{selected ? "★" : "☆"}</button>;
  };

  const detailTask = filters.x === "task" ? detail?.column : filters.task;
  const recipes = detailRow?.recipes.filter(r => detailTask === "avg" || r.task === detailTask) ?? [];
  const published = (catalog.published_defaults ?? []).filter(r => detailRow && r.model === detailRow.model &&
    r.scale === filters.scale && (detailTask === "avg" || detailTask === r.task) && (!detailRow.param || r.param === detailRow.param) &&
    !recipes.some(current => current.task === r.task && current.param === r.param && current.selection === r.selection && current.lr === r.lr));
  const choiceLabel = (row: ProjectedRow) => {
    const current = chosen(row);
    if (current) return selectionName(current) + " · " + formatLR(current.lr);
    return row.cells.some(c => c.lr !== undefined || c.activity?.length) && filters.split === "dev" ? "调参未收口" : "尚未选定";
  };

  return <>
    <div className="matrix-mode" role="group" aria-label="结果集">
      {(["dev", "test"] as const).map(mode => <button key={mode} aria-pressed={filters.split === mode}
        onClick={() => update({ split: mode })}>{mode === "dev" ? "调参" : "测试"} <span>{mode}</span></button>)}
    </div>
    <div className="matrix-sheet">
      <div className="matrix-layout">
        <div className="matrix-axis">
          <Select label="横轴" value={filters.x} choices={["task", "metric", "seed", "order", "lr"].map(id => ({ id, label: axisLabels[id as Filters["x"]] }))}
            change={x => update({ x: x as Filters["x"] })} />
          <span className="matrix-times" aria-hidden="true">×</span>
          <Select label="纵轴" value={filters.y} choices={[{ id: "model", label: "模型" }, { id: "param", label: "参数配置" }]}
            change={y => update({ y: y as Filters["y"] })} />
        </div>
        <div className="matrix-sort">
          <Select label="排序列" value={rank} choices={[{ id: "default", label: rank === "default" && sortDescription ? "默认 · " + sortDescription : "默认" }, ...rankChoices]}
            change={rank => update({ rank })} />
          <button aria-label={filters.ascending ? "切换为降序" : "切换为升序"} disabled={result.rankKey === null}
            title={result.rankKey === null ? "先选择排序列" : undefined} onClick={() => update({ ascending: !filters.ascending })}>
            {filters.ascending ? <ArrowUpNarrowWide size={16} /> : <ArrowDownWideNarrow size={16} />}
            {filters.ascending ? "升序" : "降序"}
          </button>
        </div>
      </div>
      <div className="matrix-filters">
        <Select label="底座模型" value={activeBase} choices={baseModels} change={baseModel => update({ baseModel })} />
        <Select label="Seed" value={filters.seed} choices={splitSeeds.length > 1 ? options([...splitSeeds, "avg"]) : options(splitSeeds)}
          expanded={filters.x === "seed"} change={seed => update({ seed })} />
        <Select label="任务" value={filters.task} choices={[avg, ...catalog.tasks]} expanded={filters.x === "task"} change={task => update({ task })} />
        <Select label="顺序" value={filters.order} choices={[...orders, avg]} expanded={filters.x === "order"} change={order => update({ order })} />
        <Select label="指标" value={filters.metric} choices={options(visibleMetrics)} expanded={filters.x === "metric"} change={metric => update({ metric: metric as Metric })} />
        <Select label="模型族" value={filters.model} choices={filters.y === "model" ? [{ id: "all", label: "全部模型" }, ...catalog.models] : catalog.models}
          change={model => update({ model })} />
        <Select label="参数量" value={filters.scale} choices={options(catalog.scales)} change={scale => update({ scale })} />
      </div>
      <div className="matrix-results-heading">
        <h2>{axisLabels[filters.y]} <span>×</span> {axisLabels[filters.x]}{activeBaseModelObj?.protocol && <small> · {activeBaseModelObj.protocol}</small>}</h2>
        <span>{count} / {cells.length} 格有结果</span>
      </div>
      <div className="matrix-scroll" role="region" aria-label="结果矩阵" tabIndex={0}>
        <table className={isLR ? "matrix-table matrix-trials" : "matrix-table"} aria-label="实验结果矩阵">
          <thead><tr><th scope="col">{axisLabels[filters.y]}</th>{isLR ? <th scope="col">学习率 / {filters.metric}</th> : result.columns.map(col =>
            <th key={col.key} scope="col" className={col.key === result.rankKey ? "matrix-ranked" : ""}
              aria-sort={col.key === result.rankKey ? filters.ascending ? "ascending" : "descending" : undefined}>
              <button onClick={() => update({ rank: col.key, ascending: result.rankKey === col.key ? !filters.ascending : false })}
                aria-label={"按 " + col.label + " 排序"}>{col.label}{col.key === result.rankKey && <ChevronDown size={12} className={filters.ascending ? "matrix-up" : ""} />}</button>
            </th>)}</tr></thead>
          <tbody>{result.rows.map(row => <tr key={row.key}><th scope="row">{row.label}{isLR && filters.task !== "avg" && <small className="matrix-choice">{choiceLabel(row)}</small>}</th>
            {isLR ? <td><div className="matrix-trial-list">{row.cells.length ? row.cells.map(cell =>
              <span key={cell.lr ?? "unassigned"} className={cell.lr !== undefined ? "matrix-rate-tile" : undefined} data-chosen={cell.lr !== undefined && chosen(row)?.lr === cell.lr || undefined}>
                {scoreButton(row, "", cell.lr === undefined ? "学习率" : "lr " + formatLR(cell.lr), cell)}
                {cell.lr !== undefined && starButton(row, cell.lr)}</span>) : <span className="matrix-missing">—</span>}
              <button className="matrix-add-trial" type="button" aria-label={"为 " + row.label + " 添加学习率实验"} title="添加学习率实验" onClick={() => setAdd({ model: row.model, param: row.param })}><Plus size={18} /></button>
            </div></td>
              : result.columns.map((col, index) => <td key={col.key} className={col.key === result.rankKey ? "matrix-ranked" : ""}>
                {scoreButton(row, col.key, col.label, row.cells[index])}</td>)}
          </tr>)}</tbody>
        </table>
      </div>
      {!result.rows.length && <p className="matrix-state">当前筛选条件下没有登记的参数配置。</p>}
      <footer className="matrix-legend">
        <span>{isLR ? "各行按本行的学习率排列。" : "按调参选定的默认学习率显示。"}点击格子可查看来源或缺失原因。</span>
        <details><summary>指标与均值口径</summary>
          <p>任务和顺序的 avg 要求覆盖所有对应项。Seed avg 至少需两个种子，显示种子均值 ± 样本标准差。</p>
          {catalog.metric_notes && visibleMetrics.map(metric => catalog.metric_notes?.[metric] &&
            <p key={metric}><strong>{metric}</strong>　{catalog.metric_notes[metric]}</p>)}
        </details>
      </footer>
    </div>
    {add && <TrialDialog row={add} catalog={catalog} filters={filters} notify={notify} close={() => setAdd(null)} />}
    <dialog className="matrix-detail" aria-labelledby="matrix-detail-title" ref={dialog} onClose={() => setDetail(null)}>
      {detail && <>
        <header><h2 id="matrix-detail-title">{detail.title}</h2><button className="icon" aria-label="关闭分数详情" onClick={() => dialog.current?.close()}><X size={18} /></button></header>
        {detailCell ? <>
          <p className="matrix-detail-score"><Score cell={detailCell} lrAxis={isLR} /></p>
          {detailCell.n !== undefined && <p>种子数 {detailCell.n}</p>}
          {detailCell.lr !== undefined && <p>学习率 {String(detailCell.lr)}</p>}
          {detailCell.reason && <p>{detailCell.reason}</p>}
          {!!recipes.length && <><h3>默认学习率</h3><ul>{recipes.map(r => <li key={r.task}>{r.task} · {selectionName(r)} · {String(r.lr)}
            {r.selection === "manual" && <div>{devScores.has(candidateKey(r)) ? "手选用于默认展示。" : `手选用于默认展示，候选尚无 dev ${primaryDevMetric} 分数。`}</div>}
            {r.source && <div><code>{r.source}</code></div>}{!!r.candidate_lrs?.length && <div>候选 {r.candidate_lrs.join("、")}</div>}</li>)}</ul></>}
          {!recipes.length && <p>此配置尚未选定默认学习率。</p>}
          {!!published.length && <><h3>项目来源记录</h3><ul>{published.map(r => <li key={JSON.stringify([r.task, r.param])}>
            {r.task} · {r.param} · {r.selection === "closed" ? "曾完成调参" : selectionName(r)} · {String(r.lr)}
            {r.source && <div><code>{r.source}</code></div>}{!!r.candidate_lrs?.length && <div>候选 {r.candidate_lrs.join("、")}</div>}
          </li>)}</ul></>}
          {!!detailCell.activity?.length && <><h3>关联实验（{detailCell.activity.length}）</h3>
            <ul className="matrix-activity-list">{detailCell.activity.map(a => <li key={JSON.stringify([a.machine, a.run_id, a.task, a.model, a.param, a.lr, a.marker])}>
              <strong>{activityLabel(a)} · {a.lr === undefined ? "LR 待确认" : "LR " + String(a.lr)}</strong>
              <span>{a.task} · {a.model} · {a.scale} · {a.param} · {a.split} · {a.order} · seed {a.seed}</span>
              <span>{a.slot === "current" ? "当前任务" : a.slot === "waiting" ? "等待任务" : "运行记录"}{a.lane !== undefined && " · 通道 " + a.lane}{a.position !== undefined && " · 位置 " + a.position}{a.marker && " · " + a.marker}</span>
              <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
                <span className="machine-tag">{a.machine}</span>
                {onOpenRun && !a.local && (
                  <button
                    type="button"
                    className="subtle"
                    style={{ minHeight: 24, padding: "2px 8px", fontSize: 12, color: "var(--primary)" }}
                    onClick={() => {
                      dialog.current?.close();
                      onOpenRun(a.machine, a.run_id);
                    }}
                  >
                    查看监控与日志 <ArrowUpRight size={12} />
                  </button>
                )}
              </div>
              {a.status === "queued" && <QueuedActions activity={a} notify={notify} />}
              {!!a.checked_at && <span>{a.stale ? "上次确认 " : "确认于 "}{new Date(a.checked_at * 1000).toLocaleString()}</span>}
            </li>)}</ul></>}
          {detailCell.sources.length > 0 && <><h3>数据来源</h3><ul>{detailCell.sources.map(source => <li key={source}><code>{source}</code></li>)}</ul></>}
        </> : <p>该单元格已更新，请关闭后查看当前结果。</p>}
      </>}
    </dialog>
  </>;
}

export function MatrixPage({ notify, onOpenRun }: Notice) {
  const tickets = useSyncExternalStore(subscribeTickets, ticketSnapshot);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(recentSnapshot);
  const catalog = snapshot?.catalog;
  const latest = useRef(snapshot);
  const hasFresh = useRef(false);
  const changedChoices = useRef(new Set<string>());
  const [cached, setCached] = useState(!!snapshot);
  const restore = useCallback((saved: Snapshot | null) => {
    if (!saved || hasFresh.current || (latest.current && (latest.current.savedAt ?? 0) >= (saved.savedAt ?? 0))) return false;
    latest.current = saved;
    setSnapshot(saved); setCached(true);
    return true;
  }, []);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const active = useRef<AbortController | null>(null);
  const refresh = useCallback(async (manual: boolean, force = false) => {
    if (!manual && !force && (document.hidden || active.current)) return;
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    if (manual) setLoading(true);
    try {
      const value = await api<Catalog>("/api/matrix", undefined, "GET", { background: true, signal: controller.signal });
      if (controller.signal.aborted) return;
      if (!usableCatalog(value)) throw new Error("返回的结果目录格式不完整");
      if (value.cache_info?.stale) {
        const savedAt = value.cache_info.saved_at === null ? null : value.cache_info.saved_at * 1000;
        if (savedAt !== null && !validTimestamp(savedAt)) throw new Error("缓存更新时间无效");
        let saved: Snapshot | null = null;
        if (!latest.current || (savedAt ?? 0) > (latest.current.savedAt ?? 0)) saved = { catalog: value, savedAt };
        else if (changedChoices.current.size) {
          // A local star can change while the result snapshot retains its previous timestamp.
          const keep = latest.current.catalog;
          const touched = (r: Star) => changedChoices.current.has(JSON.stringify([r.task, r.model, r.scale]));
          const replace = <T extends Star>(oldRows: T[], newRows: T[]) => [...oldRows.filter(r => !touched(r)), ...newRows.filter(touched)];
          saved = {
            ...latest.current, catalog: {
              ...keep, stars: replace(keep.stars ?? [], value.stars ?? []),
              defaults: replace(keep.defaults, value.defaults),
              published_defaults: replace(keep.published_defaults ?? keep.defaults, value.published_defaults ?? value.defaults),
            },
          };
        }
        if (saved) { latest.current = saved; setSnapshot(saved); void saveSnapshot(saved); }
        setCached(true);
      } else {
        const saved = { catalog: value, savedAt: Date.now() };
        hasFresh.current = true; latest.current = saved;
        setSnapshot(saved); setCached(false); void saveSnapshot(saved);
      }
      changedChoices.current.clear(); setError("");
    } catch (e) {
      if (!controller.signal.aborted) { setCached(!!latest.current); setError((e as Error).message); }
    } finally {
      if (active.current === controller) { active.current = null; setLoading(false); }
    }
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    void readSnapshot().then(saved => { if (!controller.signal.aborted) restore(saved); });
    void api<{ catalog: Catalog | null; saved_at: number | null }>("/api/matrix/cache", undefined, "GET",
      { background: true, signal: controller.signal }).then(reply => {
        const savedAt = reply.saved_at === null ? null : reply.saved_at * 1000;
        if (controller.signal.aborted || !usableCatalog(reply.catalog) || (savedAt !== null && !validTimestamp(savedAt))) return;
        const saved = { catalog: reply.catalog, savedAt };
        if (restore(saved)) void saveSnapshot(saved);
      }).catch(() => {});
    void refresh(true);
    const poll = () => { void refresh(false); };
    const changed = () => { void refresh(false, true); };
    const timer = window.setInterval(poll, 20_000);
    document.addEventListener("visibilitychange", poll);
    window.addEventListener("matrix-trial-updated", changed);
    const unsubMachine = subscribeMachine(changed);
    return () => {
      clearInterval(timer); controller.abort();
      unsubMachine();
      document.removeEventListener("visibilitychange", poll);
      window.removeEventListener("matrix-trial-updated", changed);
      active.current?.abort();
      active.current = null;
    };
  }, [refresh, restore]);
  const local = tickets.filter(t => ["pending", "queued", "submitting", "unknown"].includes(t.status) &&
    !catalog?.activity?.some(a => a.machine === t.draft.machine && a.run_id === t.id))
    .map(t => ({ ...t.draft, run_id: t.id, local: true, status: t.status === "unknown" ? "unknown" as const : "submitting" as const }));
  const visible = catalog && local.length ? { ...catalog, activity: [...catalog.activity ?? [], ...local] } : catalog;
  return <section className="matrix-page">
    <header className="matrix-heading"><div className="matrix-heading-title"><Grid2X2 size={24} aria-hidden="true" /><h1>结果矩阵</h1></div>
      <button disabled={loading} title="此页每 20 秒自动刷新，也可立即刷新" onClick={() => void refresh(true)}><RefreshCw size={15} />{loading ? "读取中" : "刷新"}</button></header>
    {cached && snapshot && <p className="matrix-cache-note" role="status">{snapshot.savedAt === null ? "本地缓存 · 已导入目录，更新时间待确认" : <>本地缓存 · 上次更新 <time dateTime={new Date(snapshot.savedAt).toISOString()}>{new Date(snapshot.savedAt).toLocaleString()}</time></>}</p>}
    {error && (catalog ? <details className="matrix-cache-error" role="alert"><summary>同步暂不可用，当前显示上次读取的结果。</summary><p>{error}</p></details>
      : <p className="matrix-error" role="alert">结果读取失败。{error}。此工作台尚无可用的本地快照。</p>)}
    {loading && !catalog && <p className="matrix-state" role="status">正在读取结果矩阵…</p>}
    {!!catalog?.warnings?.length && <details className="matrix-warnings"><summary>数据来源提示（{catalog.warnings.length}）</summary>
      <ul>{catalog.warnings.map(message => <li key={message}>{message}</li>)}</ul>
    </details>}
    {catalog && (catalog.tasks.length && catalog.models.length && catalog.scales.length ? <MatrixView catalog={visible!} notify={notify} onOpenRun={onOpenRun} reload={choice => {
      changedChoices.current.add(JSON.stringify([choice.task, choice.model, choice.scale]));
      return refresh(false, true);
    }} /> :
      <div className="matrix-state"><h2>暂无结果目录</h2><p>使用 <code>ai-experiment matrix import FILE</code> 导入结果后，点击刷新。</p></div>)}
  </section>;
}
