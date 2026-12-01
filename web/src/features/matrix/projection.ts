export type Metric = string;
type Split = "dev" | "test";

export const DEFAULT_METRICS = ["AA", "BWT", "FT", "AFR"] as const;
export const DEFAULT_SEEDS = [42, 43, 44] as const;
export const DEFAULT_BASE_MODEL = "Llama-3-8B-Instruct";

export interface Observation {
  base_model?: string;
  split: Split;
  seed: number;
  task: string;
  order: string;
  model: string;
  scale: string;
  param: string;
  lr: number;
  metrics: Partial<Record<Metric, number>>;
  source: string;
}

export type Activity = Omit<Observation, "source" | "metrics" | "lr"> & {
  lr?: number;
  machine: string;
  run_id: string;
  slot?: "current" | "waiting";
  observed_at?: number;
  lane?: string;
  marker?: string;
  position?: number;
  status?: "running" | "queued" | "failed" | "stopped" | "completed" | "unknown" | "submitting";
  stale?: boolean;
  local?: boolean;
  checked_at?: number;
};
type Unavailable = { base_model?: string; task: string; model: string; scale: string; param?: string; reason: string };
type Named = { id: string; label: string };
export type BaseModelOption = Named & { protocol?: string };
export type Star = Pick<Observation, "task" | "model" | "scale" | "param" | "lr"> & { base_model?: string };
export type Recipe = Star & { preferred?: boolean; selection?: "locked" | "closed" | "manual"; source?: string; candidate_lrs?: number[] };
export interface Catalog {
  version: 1;
  cache_info?: { saved_at: number | null; stale: boolean };
  base_models?: BaseModelOption[];
  tasks: (Named & { orders: string[] })[];
  models: Named[];
  scales: string[];
  metrics?: string[];
  dev_metrics?: string[];
  seeds?: number[];
  dev_seeds?: number[];
  records: Observation[];
  defaults: Recipe[];
  published_defaults?: Recipe[];
  stars?: (Star & { selected_at?: number })[];
  activity?: Activity[];
  unavailable?: Unavailable[];
  warnings?: string[];
  metric_notes?: Partial<Record<Metric, string>>;
}

export interface Filters {
  baseModel?: string;
  split: Split;
  x: "task" | "metric" | "seed" | "order" | "lr";
  y: "model" | "param";
  task: string;
  model: string;
  scale: string;
  seed: string;
  order: string;
  metric: Metric;
  rank: string;
  ascending: boolean;
}

interface Cell {
  value: number | null;
  sources: string[];
  activity?: Activity[];
  reason?: string;
  status?: string;
  sd?: number;
  n?: number;
  lr?: number;
}

type Column = { key: string; label: string };
type Row = { key: string; label: string; model: string; param?: string; starParam?: string; recipes: Recipe[]; cells: Cell[] };

export function catalogMetrics(catalog: Catalog, split: Split): string[] {
  const all = catalog.metrics?.length ? catalog.metrics : [...DEFAULT_METRICS];
  if (split === "dev") return catalog.dev_metrics?.length ? catalog.dev_metrics : [all[0]];
  return all;
}

export function catalogSeeds(catalog: Catalog, split: Split): number[] {
  const all = catalog.seeds?.length ? catalog.seeds : [...DEFAULT_SEEDS];
  if (split === "dev") return catalog.dev_seeds?.length ? catalog.dev_seeds : [all[0]];
  return all;
}

export function catalogBaseModels(catalog: Catalog): BaseModelOption[] {
  if (catalog.base_models?.length) return catalog.base_models;
  const seen = new Set<string>();
  const out: BaseModelOption[] = [];
  const add = (id?: string) => {
    const value = (id || DEFAULT_BASE_MODEL).trim();
    if (!seen.has(value)) {
      seen.add(value);
      out.push({ id: value, label: value });
    }
  };
  for (const r of catalog.records) add(r.base_model);
  for (const d of catalog.defaults) add(d.base_model);
  for (const a of catalog.activity ?? []) add(a.base_model);
  if (!out.length) add(DEFAULT_BASE_MODEL);
  return out;
}

export function initialFilters(catalog: Catalog): Filters {
  const devMetrics = catalogMetrics(catalog, "dev");
  const devSeeds = catalogSeeds(catalog, "dev");
  const baseModels = catalogBaseModels(catalog);
  return {
    baseModel: baseModels[0]?.id ?? DEFAULT_BASE_MODEL,
    split: "dev",
    x: "task",
    y: "model",
    task: "avg",
    model: "all",
    scale: catalog.scales[0] ?? "",
    seed: String(devSeeds[0] ?? 42),
    order: "1",
    metric: devMetrics[0] ?? "AA",
    rank: "default",
    ascending: false,
  };
}

export function orderCount(catalog: Catalog, task: string) {
  const tasks = catalog.tasks.filter(t => task === "avg" || task === t.id);
  return Math.max(0, ...tasks.map(t => t.orders.length));
}

function columnsFor(catalog: Catalog, f: Filters): Column[] {
  const average = { key: "avg", label: "Avg" };
  switch (f.x) {
    case "task":
      return [...catalog.tasks.map(t => ({ key: t.id, label: t.label })), average];
    case "metric":
      return catalogMetrics(catalog, f.split).map(key => ({ key, label: key }));
    case "seed": {
      const splitSeeds = catalogSeeds(catalog, f.split);
      return splitSeeds.length > 1
        ? [...splitSeeds.map(s => ({ key: String(s), label: String(s) })), average]
        : splitSeeds.map(s => ({ key: String(s), label: String(s) }));
    }
    case "order": {
      const task = catalog.tasks.find(t => t.id === f.task);
      const columns = Array.from({ length: orderCount(catalog, f.task) }, (_, i) => ({
        key: String(i + 1), label: task?.orders[i] ?? (i === 0 ? "正序" : `顺序 ${i + 1}`),
      }));
      return [...columns, average];
    }
    case "lr": return [];
  }
}

const empty = (status: string, reason: string, sources: string[] = []): Cell => ({ value: null, sources, status, reason });
const notRun = () => empty("NOT RUN", "当前记录中没有此配置的提交或评测结果");
const statusPriority = ["N/A", "RUNNING", "QUEUED", "CONNECTING", "AWAITING STATUS", "LR NOT OPTIM", "FAILED", "STOPPED", "AWAITING RESULT", "NOT MEASURED", "SELECT PARAM", "PARTIAL", "NOT RUN"];

function statusRank(cell: Pick<Cell, "status">) {
  const rank = statusPriority.findIndex(code => cell.status === code || cell.status?.endsWith(" " + code));
  return rank < 0 ? statusPriority.length : rank;
}

export function activityLabel(a: Activity) {
  const state = a.status ?? "unknown";
  if (state === "unknown") return "AWAITING STATUS";
  if (state === "completed") return "AWAITING RESULT";
  return a.machine.toUpperCase() + " " + (state === "submitting" ? "CONNECTING" : state.toUpperCase());
}

function byActivity(a: Activity, b: Activity) {
  return statusRank({ status: activityLabel(a) }) - statusRank({ status: activityLabel(b) }) || Number(a.lr === undefined) - Number(b.lr === undefined);
}

function activityStatus(activity: Activity[]): Cell | undefined {
  if (!activity.length) return;
  const sorted = [...activity].sort(byActivity);
  const first = sorted[0];
  const state = first.status ?? "unknown";
  const explanations = {
    running: "此实验正在运行", queued: "此实验已排队", unknown: "已登记请求，等待调度器首次确认",
    submitting: "后台正在连接所选机器并提交请求",
    completed: "运行已完成，尚未收录该格的评测结果", stopped: "此实验已停止", failed: "此实验执行失败",
  };
  const checked = first.checked_at && state !== "unknown" ? "。上次确认于 " + new Date(first.checked_at * 1000).toLocaleString() : "";
  const sources = [...new Set(sorted.map(a => a.machine + "/" + a.run_id))];
  return { ...empty(activityLabel(first), (first.stale ? "显示上次确认状态。" : "") + explanations[state] + checked, sources), activity: sorted };
}
function active(a: Activity) {
  return !a.status || ["running", "queued", "submitting", "unknown"].includes(a.status);
}
function mergeActivity(cells: Cell[]) {
  return [...new Set(cells.flatMap(c => c.activity ?? []))].sort(byActivity);
}
const mean = (values: number[]) => values.reduce((sum, v) => sum + v, 0) / values.length;

// Task/order coverage must match within a seed. Only then can independent seed scores be averaged.
function combine(cells: Cell[], reason: string): Cell {
  if (!cells.length) return notRun();
  if (cells.length === 1) return cells[0];
  const missing = cells.filter(c => c.value === null);
  if (missing.length) {
    const top = missing.sort((a, b) => statusRank(a) - statusRank(b))[0];
    const complete = cells.length - missing.length;
    const status = complete && top.status === "NOT RUN" ? "PARTIAL" : top.status!;
    return {
      ...empty(status, reason + "（" + complete + "/" + cells.length + "）。" + top.reason,
        [...new Set(cells.flatMap(c => c.sources))]), activity: mergeActivity(cells),
    };
  }
  const cell: Cell = {
    value: mean(cells.map(c => c.value!)), activity: mergeActivity(cells),
    sources: [...new Set(cells.flatMap(c => c.sources))],
  };
  if (cells.every(c => c.lr === cells[0].lr)) cell.lr = cells[0].lr;
  return cell;
}

function makeIndex(catalog: Catalog, f: Filters) {
  const splitSeeds = catalogSeeds(catalog, f.split);
  const activeBaseModel = f.baseModel ?? catalogBaseModels(catalog)[0]?.id ?? DEFAULT_BASE_MODEL;
  const matchBase = (entry: { base_model?: string }) => (entry.base_model || DEFAULT_BASE_MODEL) === activeBaseModel;
  const records = catalog.records.filter(r => matchBase(r) && r.scale === f.scale && r.split === f.split);
  const raw = (catalog.activity ?? []).filter(a => matchBase(a) && a.scale === f.scale && a.split === f.split);
  // A run-level binding may accompany the same confirmed slot at a known learning rate.
  const activity = raw.filter(a => a.lr !== undefined || !raw.some(b => b.lr !== undefined && b.machine === a.machine &&
    b.run_id === a.run_id && b.model === a.model && b.param === a.param && b.task === a.task &&
    b.order === a.order && b.seed === a.seed && b.status === a.status && (!a.slot || a.slot === b.slot) &&
    (!a.lane || a.lane === b.lane) && (a.position === undefined || a.position === b.position)));
  const unavailable = (catalog.unavailable ?? []).filter(a => matchBase(a) && a.scale === f.scale);
  const entries = [...records, ...activity];
  const defaults = catalog.defaults.filter(d => matchBase(d) && d.scale === f.scale);
  const key = (...parts: (string | number)[]) => JSON.stringify(parts);
  const lookup = new Map(records.map(r => [key(r.model, r.param, r.task, r.order, r.seed, r.lr), r]));
  function recipe(model: string, param: string | undefined, task: string) {
    const choices = defaults.filter(d => d.model === model && d.task === task);
    if (param !== undefined) return choices.find(d => d.param === param);
    return choices.find(d => d.preferred) ?? (choices.length === 1 ? choices[0] : undefined);
  }
  function candidateParam(model: string, param: string | undefined, task: string) {
    if (param !== undefined) return param;
    const selected = recipe(model, undefined, task);
    if (selected) return selected.param;
    const names = new Set(entries.filter(r => r.model === model && r.task === task).map(r => r.param));
    if (names.size === 1) return [...names][0];
  }

  function score(model: string, param: string | undefined, cell: Filters, lr?: number): Cell {
    const tasks = catalog.tasks.filter(t => cell.task === "avg" || cell.task === t.id);
    const requestedSeeds = cell.seed === "avg" ? splitSeeds : [Number(cell.seed)];
    const bySeed = requestedSeeds.map(seed => {
      const byTask = tasks.map(task => {
        const selected = recipe(model, param, task.id);
        const rate = lr ?? selected?.lr;
        const name = selected?.param ?? candidateParam(model, param, task.id);
        const blocked = unavailable.find(a => a.model === model && a.task === task.id && (a.param === undefined || a.param === name));
        if (blocked) return empty("N/A", blocked.reason);
        const orders = cell.order === "avg" ? task.orders : [task.orders[Number(cell.order) - 1]];
        const byOrder = orders.map(order => {
          if (!order) return empty("N/A", "此基准没有该任务顺序");
          const matches = (r: Pick<Observation, "model" | "task" | "param" | "order" | "seed">) =>
            r.model === model && r.task === task.id && (name === undefined || r.param === name) && r.order === order && r.seed === seed;
          const record = name !== undefined && rate !== undefined
            ? lookup.get(key(model, name, task.id, order, seed, rate)) : undefined;
          const value = record?.metrics[cell.metric];
          const pinnedRate = lr ?? (cell.x !== "lr" && selected?.selection === "manual" ? selected.lr : undefined);
          const attempts = activity.filter(a => matches(a) && (pinnedRate !== undefined ? a.lr === pinnedRate : active(a) || rate === undefined || a.lr === rate));
          if (record && value !== undefined) return { value, sources: [record.source], lr: rate, activity: activityStatus(attempts.filter(active))?.activity };
          const live = activityStatus(attempts);
          if (live && attempts.some(active)) return live;
          if (record) return empty("NOT MEASURED", `此评测缺少 ${cell.metric} 所需的测量`, [record.source]);
          const candidates = records.filter(matches);
          if (rate === undefined && candidates.length) {
            if (name === undefined && new Set(candidates.map(r => r.param)).size > 1)
              return empty("SELECT PARAM", "模型族有多个参数配置，选择参数行可查看各自的结果");
            return empty("LR NOT OPTIM", "已有该配置的候选成绩，默认学习率尚未确定", candidates.map(r => r.source));
          }
          if (live) return live;
          return notRun();
        });
        return combine(byOrder, "该基准的任务顺序尚未收齐");
      });
      return combine(byTask, "所有基准都有结果后显示任务均值");
    });
    if (cell.seed !== "avg") return bySeed[0];
    const observed = bySeed.filter(c => c.value !== null);
    if (observed.length < 2) {
      const pending = bySeed.filter(c => c.value === null).sort((a, b) => statusRank(a) - statusRank(b))[0];
      return {
        ...empty(pending?.status ?? "NOT RUN", `已有 ${observed.length} 个完整 seed，至少需要两个才能计算均值与标准差。` + (pending?.reason ?? ""),
          [...new Set(bySeed.flatMap(c => c.sources))]), activity: mergeActivity(bySeed),
      };
    }
    const result = combine(observed, "");
    const variance = observed.reduce((sum, c) => sum + (c.value! - result.value!) ** 2, 0) / (observed.length - 1);
    return { ...result, activity: mergeActivity(bySeed), sd: Math.sqrt(variance), n: observed.length };
  }

  function learningRates(model: string, param: string | undefined) {
    const tasks = catalog.tasks.filter(t => f.task === "avg" || t.id === f.task);
    const rates = new Set<number>();
    for (const task of tasks) {
      const name = candidateParam(model, param, task.id);
      for (const r of entries) {
        if (r.lr !== undefined && r.model === model && r.param === name && r.task === task.id &&
          (f.seed === "avg" || r.seed === Number(f.seed)) &&
          (f.order === "avg" || r.order === task.orders[Number(f.order) - 1])) rates.add(r.lr);
      }
    }
    return [...rates].sort((a, b) => a - b);
  }
  return { score, learningRates, defaults, activity, recipe, candidateParam };
}

export function projectMatrix(catalog: Catalog, filters: Filters) {
  const allowedMetrics = catalogMetrics(catalog, filters.split);
  const allowedSeeds = catalogSeeds(catalog, filters.split);
  const normalizedMetric = allowedMetrics.includes(filters.metric) ? filters.metric : allowedMetrics[0] ?? "AA";
  const normalizedSeed = (filters.seed === "avg" && allowedSeeds.length > 1) || allowedSeeds.map(String).includes(filters.seed)
    ? filters.seed
    : String(allowedSeeds[0] ?? 42);
  const f: Filters = { ...filters, metric: normalizedMetric, seed: normalizedSeed };
  const index = makeIndex(catalog, f);
  const columns = columnsFor(catalog, f);
  const rows: Row[] = [];
  const models = f.y === "param" && f.model === "all" ? catalog.models.slice(0, 1)
    : catalog.models.filter(m => f.model === "all" || m.id === f.model);
  for (const model of models) {
    const params: (string | undefined)[] = f.y === "model" ? [undefined] : [...new Set(
      [...catalog.records, ...index.defaults, ...index.activity].filter(r => r.model === model.id && r.scale === f.scale).map(r => r.param)
    )].sort((a, b) => a.localeCompare(b));
    if (!params.length) params.push(undefined);
    for (const param of params) {
      const cells = f.x === "lr"
        ? index.learningRates(model.id, param).map(lr => ({ ...index.score(model.id, param, f, lr), lr }))
        : columns.map(c => index.score(model.id, param, { ...f, [f.x]: c.key }));
      if (f.x === "lr") {
        const group = index.score(model.id, param, f);
        const pending = activityStatus((group.activity ?? []).filter(a => active(a) && a.lr === undefined));
        if (pending) cells.push(pending);
        else if (!cells.length) cells.push(group);
      }
      const recipes = catalog.tasks.map(t => index.recipe(model.id, param, t.id)).filter((r): r is Recipe => !!r);
      rows.push({
        key: JSON.stringify([model.id, param]), label: param ?? (f.y === "param" ? "默认配置" : model.label),
        model: model.id, param, recipes, starParam: f.task === "avg" ? undefined : index.candidateParam(model.id, param, f.task), cells,
      });
    }
  }
  if (f.x === "lr") {
    const count = rows.reduce((n, row) => Math.max(n, row.cells.filter(cell => cell.lr !== undefined).length), 0);
    for (let i = 1; i <= count; i++) columns.push({ key: String(i), label: `第 ${i} 个学习率` });
  }
  const primaryMetric = allowedMetrics[0] ?? "AA";
  const automatic = f.x === "metric" ? primaryMetric : f.x === "lr" ? null
    : f.x === "seed" && allowedSeeds.length === 1 ? String(allowedSeeds[0]) : "avg";
  const rankKey = columns.some(c => c.key === f.rank) ? f.rank : automatic;
  const position = columns.findIndex(c => c.key === rankKey);
  if (position >= 0) {
    rows.sort((a, b) => {
      const left = a.cells[position]?.value, right = b.cells[position]?.value;
      if (left == null || right == null) return Number(left == null) - Number(right == null);
      return f.ascending ? left - right : right - left;
    });
  }
  return { columns, rows, rankKey };
}
