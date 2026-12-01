import { getActiveMachine, machineStorage } from "../../app/machine";
import { useEffect, useMemo, useState } from "react";
import { ArrowRightLeft, Pause, Play, Square, GripVertical, RefreshCw, Trash2, Zap } from "lucide-react";
import { api, items, type Run } from "../../app/api";
import { remainingLabel } from "./eta";
import { orderMonitorRuns } from "./order";
import { QueueMoveModal, type TargetMachineOption } from "./QueueMoveModal";
import { QueueParallelStartModal, type ParallelStartRun } from "./QueueParallelStartModal";
import { RunDetailTimeline } from "./RunDetailTimeline";
import { queueEditorOwner } from "../parameters/queueEdit";
import { Empty, Modal } from "../../app/ui";
import { move } from "../parameters/values";
import { ChartTitleInputs, normalizeChartTitle, type TitleSettings } from "../analysis/ChartTitleInputs";
import { curveMetricOptions } from "../analysis/metrics";
import { curveAxes, axisTitle, snapshotCaption } from "../analysis/axes";
import {
  ExperimentChart,
  seriesColors,
  type Series,
  type ChartSettings,
} from "../analysis/ExperimentChart";

export const statusNames: Record<string, string> = {
  queued: "排队中",
  running: "运行中",
  completed: "已完成",
  failed: "失败",
  stopped: "已停止",
  paused: "已暂停",
  starting: "启动中",
  stopping: "停止中",
  accepted: "已提交",
  external_running: "终端启动",
  external_exited: "进程已退出",
};

type MachineMonitorCache = {
  runs: Run[];
  queue: any;
  plot?: { key: string; series: Series[] };
  hidden: Set<string>;
};

const monitorCaches = new Map<string, MachineMonitorCache>();
function cacheForMachine(): MachineMonitorCache {
  const k = getActiveMachine() || "__primary__";
  let entry = monitorCaches.get(k);
  if (!entry) {
    entry = { runs: [], queue: { runs: [], paused: false }, hidden: new Set<string>() };
    monitorCaches.set(k, entry);
  }
  return entry;
}

const removableStatuses = ["paused", "stopped", "failed", "completed", "external_exited"];
const batchCleanableStatuses = ["paused", "stopped", "failed", "completed"];

function initialComparisons(): string[] {
  try {
    const ids = JSON.parse(machineStorage.getItem("monitor.comparisons") || "[]");
    return Array.isArray(ids) ? ids.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

export function MonitorPage({
  notify,
  onEdit,
  onEditClosed,
  modeFocus = "curve",
  initialRunId,
}: {
  notify: (s: string) => void;
  onEdit?: (run: Run) => Promise<void>;
  onEditClosed?: (id: string) => void;
  modeFocus?: "curve" | "timeline";
  initialRunId?: string;
}) {
  const mCache = cacheForMachine();
  const [runs, setRuns] = useState<Run[]>(mCache.runs),
    [queue, setQueue] = useState<any>(mCache.queue),
    [selected, setSelected] = useState(
      () => initialRunId || new URLSearchParams(location.search).get("run") || "",
    ),
    [runFilter, setRunFilter] = useState<"all" | "active" | "failed" | "ended">("all"),
    [curveManualOpen, setCurveManualOpen] = useState(false),
    [stop, setStop] = useState(""),
    [stopAction, setStopAction] = useState<"stop" | "pause">("stop"),
    [pauseAlso, setPauseAlso] = useState(false),
    [drag, setDrag] = useState(0),
    [series, setSeries] = useState<Series[]>(
      mCache.plot?.key === JSON.stringify(["val_ppl", initialComparisons()]) ? mCache.plot.series : [],
    ),
    [metric, setMetric] = useState("val_ppl"),
    [axis, setAxis] = useState("tokens"),
    [metrics, setMetrics] = useState<string[]>(curveMetricOptions([])),
    [titleSettings, setTitleSettings] = useState<TitleSettings>(() => {
      try {
        const saved = machineStorage.getItem("monitor.title.v2");
        return normalizeChartTitle({
          ...(saved ? JSON.parse(saved) : { title: machineStorage.getItem("monitor.title") || "" }),
          metric: "val_ppl",
        });
      } catch {
        return normalizeChartTitle({ metric: "val_ppl", title: "" });
      }
    }),
    [appearance, setAppearance] = useState<Record<string, { name?: string; color?: string; order?: number }>>(() => {
      try {
        return JSON.parse(machineStorage.getItem("monitor.appearance") || "{}");
      } catch {
        return {};
      }
    }),
    [appearanceDrag, setAppearanceDrag] = useState("");
  const [history, setHistory] = useState<any[]>([]),
    [comparisons, setComparisons] = useState<string[]>(initialComparisons);
  const [historyLoaded, setHistoryLoaded] = useState(false);
  const [curveWarning, setCurveWarning] = useState("");
  const [curveLoading, setCurveLoading] = useState(true);
  const [refreshError, setRefreshError] = useState("");
  const [runsLoaded, setRunsLoaded] = useState(mCache.runs.length > 0);
  const [sourceMachineName, setSourceMachineName] = useState("");
  const [targetMachines, setTargetMachines] = useState<TargetMachineOption[]>([]);
  const [moveModalIds, setMoveModalIds] = useState<string[] | null>(null);
  const [parallelRun, setParallelRun] = useState<ParallelStartRun | null>(null);

  useEffect(() => {
    let alive = true;
    const loadMachines = async () => {
      try {
        const inv = await api<{ current?: string; primary?: string; names?: string[]; items?: { name: string; label?: string }[] }>(
          "/api/machines",
          undefined,
          "GET",
          { background: true },
        );
        if (!alive) return;
        const current = getActiveMachine() || inv.primary || inv.current || "";
        setSourceMachineName(current);
        const allItems = inv.items?.length
          ? inv.items
          : (inv.names || []).map((name) => ({ name, label: name }));
        const others = allItems.filter((m) => m.name && m.name !== current);
        if (!others.length) {
          setTargetMachines([]);
          return;
        }
        try {
          const fleet = await api<{ machines?: TargetMachineOption[] }>("/api/fleet/monitor", undefined, "GET", { background: true });
          if (!alive) return;
          const byName = new Map((fleet.machines || []).map((m) => [m.name, m]));
          setTargetMachines(
            others.map((m) => ({
              name: m.name,
              label: m.label || byName.get(m.name)?.label || m.name,
              running_count: byName.get(m.name)?.running_count,
              queued_count: byName.get(m.name)?.queued_count,
            })),
          );
        } catch {
          if (alive) setTargetMachines(others.map((m) => ({ name: m.name, label: m.label || m.name })));
        }
      } catch {
        if (alive) setTargetMachines([]);
      }
    };
    void loadMachines();
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    if (initialRunId) setSelected(initialRunId);
  }, [initialRunId]);

  async function refresh() {
    const cache = cacheForMachine();
    const [r, q] = await Promise.all([
      api("/api/runs", undefined, undefined, { background: true }),
      api("/api/queue", undefined, undefined, { background: true }),
    ]);
    cache.runs = items<Run>(r).filter((run) => !cache.hidden.has(run.id));
    cache.queue = q;
    setRuns(cache.runs);
    setRunsLoaded(true);
    setQueue(q);
    setRefreshError("");
  }

  useEffect(() => {
    machineStorage.setItem("monitor.title.v2", JSON.stringify(titleSettings));
    machineStorage.setItem("monitor.appearance", JSON.stringify(appearance));
  }, [titleSettings, appearance]);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        await refresh();
      } catch {
        setRefreshError("连接已中断，显示上次数据。请检查 VPN 与 SSH 隧道；恢复后自动重连。训练继续运行。");
      }
      if (active) timer = setTimeout(poll, 3000);
    };
    void poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, []);

  useEffect(() => {
    let active = true;
    const refreshHistory = () =>
      api("/api/history", undefined, undefined, { background: true })
        .then((x) => {
          if (!active) return;
          const visible = items(x).filter((h) => !["archived", "removed", "tracking"].includes(h.visibility));
          setHistory(visible);
          setHistoryLoaded(true);
          const ids = new Set(visible.map((h) => h.id));
          setComparisons((current) => current.filter((id) => ids.has(id)));
        })
        .catch(() => {});
    void refreshHistory();
    const timer = setInterval(refreshHistory, 10000);
    window.addEventListener("workspace-sync-changed", refreshHistory);
    window.addEventListener("history-order-changed", refreshHistory);
    return () => {
      active = false;
      clearInterval(timer);
      window.removeEventListener("workspace-sync-changed", refreshHistory);
      window.removeEventListener("history-order-changed", refreshHistory);
    };
  }, []);

  const liveRuns = useMemo(
    () => runs.filter((run) => ["running", "starting", "stopping", "external_running"].includes(run.status)),
    [runs],
  );
  const liveIdsKey = JSON.stringify(liveRuns.map((run) => run.id));
  const comparisonHistory = useMemo(
    () =>
      history.filter(
        (h) =>
          !liveRuns.some(
            (run) =>
              h.id === run.id ||
              (h.source?.kind === "remote" &&
                run.remote_path &&
                h.source.path?.replace(/\/+$/, "") === run.remote_path.replace(/\/+$/, "") &&
                (h.source.ssh_alias || h.source.alias || "gpu") === (run.ssh_alias || "gpu")),
          ),
      ),
    [history, liveRuns],
  );

  useEffect(() => {
    if (!historyLoaded) return;
    const allowed = new Set(comparisonHistory.map((h) => h.id));
    setComparisons((current) => current.filter((id) => allowed.has(id)));
  }, [historyLoaded, JSON.stringify(comparisonHistory.map((h) => h.id))]);

  useEffect(() => {
    machineStorage.setItem("monitor.comparisons", JSON.stringify(comparisons));
  }, [JSON.stringify(comparisons)]);

  useEffect(() => {
    let alive = true;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const liveIds: string[] = JSON.parse(liveIdsKey);
    const load = async () => {
      if (alive) setCurveLoading(true);
      try {
        const x = await api(
          "/api/analysis/series",
          {
            history_ids: [...new Set([...liveIds, ...comparisons])],
            live_ids: liveIds,
            metric,
            x_axis: axis,
          },
          undefined,
          { background: true, signal: controller.signal },
        );
        if (alive) {
          const available: string[] = x.metrics || [];
          const options = curveMetricOptions(available);
          setMetrics(options);
          if (!options.includes(metric)) setMetric(options[0]);
          setSeries(x.series || []);
          setCurveWarning((x.warnings || []).join("；"));
          cacheForMachine().plot = { key: JSON.stringify([metric, comparisons]), series: x.series || [] };
        }
      } catch (e) {
        if (alive) setCurveWarning(`更新暂时失败，保留上次曲线：${(e as Error).message}`);
      }
      if (alive) setCurveLoading(false);
      if (alive) timer = setTimeout(load, 3000);
    };
    void load();
    return () => {
      alive = false;
      controller.abort();
      clearTimeout(timer);
    };
  }, [metric, axis, JSON.stringify(comparisons), liveIdsKey]);

  async function action(fn: () => Promise<unknown>) {
    try {
      await fn();
      await refresh();
    } catch (e) {
      notify((e as Error).message);
    }
  }

  async function removeRecord(id: string) {
    const cache = cacheForMachine();
    const record = runs.find((run) => run.id === id);
    if (!record || cache.hidden.has(id)) return;
    const index = runs.findIndex((run) => run.id === id);
    cache.hidden.add(id);
    cache.runs = cache.runs.filter((run) => run.id !== id);
    setRuns((current) => current.filter((run) => run.id !== id));
    if (selected === id) setSelected("");
    try {
      await api(`/api/runs/${id}/remove`, { confirmed: true }, undefined, { background: true });
      notify("已删除监控记录，历史和实验文件均保留");
    } catch (error) {
      cache.hidden.delete(id);
      const restore = (current: Run[]) => {
        if (current.some((run) => run.id === id)) return current;
        const next = [...current];
        next.splice(Math.min(index, next.length), 0, record);
        return next;
      };
      cache.runs = restore(cache.runs);
      setRuns(restore);
      notify(`删除未完成，记录已恢复：${(error as Error).message}`);
    }
  }

  const batchCleanableRuns = useMemo(
    () => runs.filter((r) => !r.external && batchCleanableStatuses.includes(r.status)),
    [runs],
  );

  async function clearFinishedRecords() {
    if (!batchCleanableRuns.length) return;
    const cache = cacheForMachine();
    const ids = new Set(batchCleanableRuns.map((r) => r.id));
    ids.forEach((id) => cache.hidden.add(id));
    cache.runs = cache.runs.filter((r) => !ids.has(r.id));
    setRuns((current) => current.filter((r) => !ids.has(r.id)));
    if (ids.has(selected)) setSelected("");
    try {
      const res = await api<{ count: number }>("/api/runs/remove-finished", { confirmed: true }, "POST", { background: true });
      notify(`已清理 ${res.count ?? ids.size} 条已结束监控记录（历史与实验文件均保留）`);
    } catch (error) {
      ids.forEach((id) => cache.hidden.delete(id));
      await refresh().catch(() => {});
      notify(`批量清理未完成：${(error as Error).message}`);
    }
  }

  const settings = useMemo<ChartSettings>(
    () =>
      normalizeChartTitle({
        xAxis: axis,
        ...titleSettings,
        metric,
        xLabel: axisTitle(axis),
        yLabel: metric,
        xScale: "linear",
        yScale: metric.toLowerCase().includes("ppl") ? "logarithmic" : "linear",
        width: 1536,
        height: 1044,
        pixelRatio: 1.5,
        xMin: axis === "tokens" ? 0 : undefined,
        yMin: metric.endsWith("_cosine") ? -1 : undefined,
        yMax: metric.endsWith("_cosine") ? 1 : undefined,
      }),
    [metric, axis, titleSettings],
  );

  const orderedSeries = useMemo(
    () =>
      [...series].sort(
        (a, b) => (appearance[a.id]?.order ?? series.indexOf(a)) - (appearance[b.id]?.order ?? series.indexOf(b)),
      ),
    [series, appearance],
  );

  const listedRun = runs.find((run) => run.id === selected);
  const [extraRun, setExtraRun] = useState<Run>();
  const [detailError, setDetailError] = useState("");
  const needDetail = !!selected && runsLoaded && !listedRun;

  useEffect(() => {
    setDetailError("");
    if (!needDetail) return;
    const controller = new AbortController();
    api("/api/runs/" + encodeURIComponent(selected), undefined, undefined, { signal: controller.signal, background: true })
      .then((r) => {
        if (!controller.signal.aborted) setExtraRun(r);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setDetailError(e.message);
      });
    return () => controller.abort();
  }, [selected, needDetail]);

  const selectedRun = listedRun || (extraRun?.id === selected ? extraRun : undefined);
  const activeRuns = runs.filter((r) => ["running", "starting", "external_running"].includes(r.status));
  const training = selectedRun?.parameters?.training;
  const logSteps = training
    ? Number(training.max_steps) || Math.floor(Number(training.train_samples) / Number(training.global_batch_size)) * Number(training.epochs)
    : undefined;

  const orderedAllRuns = useMemo(() => orderMonitorRuns(runs, queue.runs || []), [runs, queue.runs]);
  const filteredRuns = useMemo(() => {
    if (runFilter === "active") return orderedAllRuns.filter((r) => ["running", "starting", "stopping", "external_running"].includes(r.status));
    if (runFilter === "failed") return orderedAllRuns.filter((r) => r.status === "failed");
    if (runFilter === "ended") return orderedAllRuns.filter((r) => removableStatuses.includes(r.status));
    return orderedAllRuns;
  }, [orderedAllRuns, runFilter]);

  const collapseEmptyCurve = modeFocus === "timeline" && !series.length && !comparisons.length && !curveLoading && !curveManualOpen;

  const curveContent = (
    <>
      <div className="toolbar">
        <label>
          指标{" "}
          <select aria-label="指标" value={metric} onChange={(e) => setMetric(e.target.value)}>
            {metrics.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <ChartTitleInputs
          metric={metric}
          settings={settings}
          onChange={(patch) => setTitleSettings((current) => normalizeChartTitle({ ...current, ...patch, metric }))}
        />
        <details>
          <summary>历史对照（{comparisons.length}）</summary>
          <button
            className="subtle"
            onClick={() =>
              setComparisons(comparisons.length === comparisonHistory.length ? [] : comparisonHistory.map((h) => h.id))
            }
          >
            {comparisons.length === comparisonHistory.length ? "取消全选" : "全选"}
          </button>
          {comparisonHistory.map((h) => (
            <label className="check" key={h.id}>
              <input
                type="checkbox"
                checked={comparisons.includes(h.id)}
                onChange={(e) =>
                  setComparisons(e.target.checked ? [...comparisons, h.id] : comparisons.filter((id) => id !== h.id))
                }
              />
              {h.name || h.display_name}
            </label>
          ))}
        </details>
        <label>
          横轴{" "}
          <select aria-label="运行监控横轴" value={axis} onChange={(event) => setAxis(event.target.value)}>
            {curveAxes.map((axis) => (
              <option key={axis.value} value={axis.value}>
                {axis.label}
              </option>
            ))}
          </select>
        </label>
      </div>
      {axis !== "tokens" && snapshotCaption(series) && <small className="muted">最新训练日志窗口：{snapshotCaption(series)}</small>}
      {curveWarning && <p className="warning">{curveWarning}</p>}
      {series.length ? (
        <ExperimentChart series={orderedSeries} settings={settings} appearance={appearance} />
      ) : (
        <Empty>
          {curveLoading ? (
            <span role="status">
              <span className="spinner" /> 正在读取运行曲线…
            </span>
          ) : (
            `当前没有可绘制的 ${metric} 数据`
          )}
        </Empty>
      )}
      {!!series.length && (
        <details className="chart-appearance">
          <summary>编辑图例、顺序与配色</summary>
          {orderedSeries.map((s, i) => (
            <div
              key={s.id}
              className="row"
              draggable
              onDragStart={() => setAppearanceDrag(s.id)}
              onDragOver={(e) => e.preventDefault()}
              onDrop={() => {
                const from = orderedSeries.findIndex((x) => x.id === appearanceDrag);
                if (from < 0 || from === i) return;
                const next = [...orderedSeries];
                const [item] = next.splice(from, 1);
                next.splice(i, 0, item);
                setAppearance(Object.fromEntries(next.map((x, index) => [x.id, { ...appearance[x.id], order: index }])));
              }}
            >
              <GripVertical size={14} />
              <input
                type="color"
                value={seriesColors(orderedSeries, appearance)[i]}
                onChange={(e) => {
                  if (
                    Object.entries(appearance).some(
                      ([id, value]) => id !== s.id && value.color?.toLowerCase() === e.target.value.toLowerCase(),
                    )
                  ) {
                    notify("每条曲线需要使用不同颜色");
                    return;
                  }
                  setAppearance((a) => ({ ...a, [s.id]: { ...a[s.id], color: e.target.value } }));
                }}
              />
              <input
                aria-label={`${s.name} 图例`}
                value={appearance[s.id]?.name ?? s.name}
                onChange={(e) => setAppearance((a) => ({ ...a, [s.id]: { ...a[s.id], name: e.target.value.trim() } }))}
              />
            </div>
          ))}
        </details>
      )}
    </>
  );

  return (
    <>
      <div className="page-heading">
        <div>
          <span className="eyebrow">LIVE MONITOR</span>
          <h1>运行监控</h1>
          <p>运行留在云端。断开工作台，不会中断训练与队列。</p>
        </div>
        <div className="row">
          <label>
            实验曲线与日志{" "}
            <select aria-label="查看实验曲线与日志" value={selected} onChange={(e) => setSelected(e.target.value)}>
              <option value="">选择实验查看阶段回测与日志</option>
              {selected && !activeRuns.some((r) => r.id === selected) && (
                <option value={selected}>{selectedRun?.display_name || "所选实验"}</option>
              )}
              {activeRuns.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.display_name}
                </option>
              ))}
            </select>
          </label>
          <button onClick={() => action(() => api("/api/connection/refresh", {}))}>
            <RefreshCw size={15} />
            刷新
          </button>
        </div>
      </div>
      {refreshError && (
        <p className="warning" role="status">
          {refreshError}
        </p>
      )}
      {selected && (
        <section className="panel run-detail">
          <div className="panel-heading">
            <h3>{selectedRun?.display_name || "实验曲线与日志"}</h3>
            <div className="row">
              {["running", "starting"].includes(runs.find((x) => x.id === selected)?.status || "") && (
                <>
                  <button
                    onClick={() => {
                      setStopAction("pause");
                      setPauseAlso(false);
                      setStop(selected);
                    }}
                  >
                    <Pause size={14} />
                    暂停实验
                  </button>
                  <button
                    className="danger"
                    onClick={() => {
                      setStopAction("stop");
                      setPauseAlso(false);
                      setStop(selected);
                    }}
                  >
                    <Square size={14} />
                    停止实验
                  </button>
                </>
              )}
              {runs.find((x) => x.id === selected)?.status === "external_running" &&
                (runs.find((x) => x.id === selected)?.adopted ? (
                  <button
                    onClick={() => {
                      setStopAction("pause");
                      setPauseAlso(false);
                      setStop(selected);
                    }}
                  >
                    <Pause size={14} />
                    暂停实验
                  </button>
                ) : (
                  <button
                    onClick={() =>
                      action(async () => {
                        await api(`/api/runs/${selected}/adopt`, {});
                        notify("进程身份已验证并接管，训练继续运行");
                      })
                    }
                  >
                    接管进程
                  </button>
                ))}
            </div>
          </div>
          {selectedRun ? (
            <RunDetailTimeline
              key={selected}
              run={selectedRun}
              runs={runs}
              position={(queue.runs || []).findIndex((r: Run) => r.id === selected) + 1}
              logSteps={logSteps}
            />
          ) : (
            <p>{detailError || "正在读取实验详情…"}</p>
          )}
        </section>
      )}

      {collapseEmptyCurve ? (
        <section className="panel live-chart-panel live-chart-collapsed">
          <div className="panel-heading">
            <div>
              <h3>当前运行曲线</h3>
              <small className="muted">当前模式以阶段评测与队列为主（尚无连续 {metric} 轨迹点，点击下方实验可查看阶段回测与实时日志）</small>
            </div>
            <button type="button" className="subtle" onClick={() => setCurveManualOpen(true)}>
              展开连续曲线与历史对照
            </button>
          </div>
        </section>
      ) : (
        <section className="panel live-chart-panel">
          <div className="panel-heading">
            <div>
              <h3>当前运行曲线</h3>
              <small className="muted">实时读取正在运行实验的指标</small>
            </div>
            <div className="row">
              {modeFocus === "timeline" && !series.length && curveManualOpen && (
                <button type="button" className="subtle" onClick={() => setCurveManualOpen(false)}>
                  收起
                </button>
              )}
              <span className="count">{series.length}</span>
            </div>
          </div>
          {curveContent}
        </section>
      )}

      <div className="monitor-grid">
        <section className="panel">
          <div className="panel-heading" style={{ flexWrap: "wrap", gap: 8 }}>
            <div className="row">
              <h3>实验</h3>
              <span className="count">{runs.length}</span>
            </div>
            <div className="row" style={{ flexWrap: "wrap" }}>
              {runs.length > 3 && (
                <div className="monitor-filter-pills" role="group" aria-label="实验状态筛选">
                  {([
                    ["all", "全部"],
                    ["active", "运行中"],
                    ["failed", "失败"],
                    ["ended", "已结束"],
                  ] as const).map(([key, label]) => (
                    <button
                      key={key}
                      type="button"
                      className={runFilter === key ? "active" : "subtle"}
                      onClick={() => setRunFilter(key)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              )}
              {batchCleanableRuns.length > 1 && (
                <button
                  type="button"
                  className="subtle"
                  title="仅清理监控列表中的已结束记录，保留全部历史与实验文件"
                  onClick={() => void clearFinishedRecords()}
                >
                  <Trash2 size={13} />
                  清理已结束 ({batchCleanableRuns.length})
                </button>
              )}
            </div>
          </div>
          {!runs.length ? (
            <Empty>在配置实验中启动或加入队列。</Empty>
          ) : !filteredRuns.length ? (
            <Empty>当前筛选条件下没有匹配的实验。</Empty>
          ) : (
            filteredRuns.map((r) => (
              <div className="run-entry" key={r.id}>
                <button
                  className={`run-row ${selected === r.id ? "selected" : ""}`}
                  onClick={() => {
                    setSelected(r.id);
                    requestAnimationFrame(() => document.querySelector(".run-detail")?.scrollIntoView({ block: "start" }));
                  }}
                >
                  <span>
                    <strong>{r.display_name}</strong>
                    <small>
                      {r.gpu_ids?.length ? `GPU ${r.gpu_ids.join(", ")}` : "等待分配"}
                      {r.progress && !r.progress_timing?.bar ? ` · ${r.progress}` : ""}
                      {remainingLabel(r) ? ` · 剩余 ${remainingLabel(r)}` : ""}
                      {r.queue_name && r.queue_name !== "-" ? ` · 队列 ${r.queue_name}` : ""}
                    </small>
                  </span>
                  <span className={`status ${r.status}`}>{statusNames[r.status] || r.status}</span>
                </button>
                {r.status !== "running" && (
                  <button
                    className="icon danger"
                    aria-label={`删除 ${r.display_name} 的监控记录`}
                    title={removableStatuses.includes(r.status) ? "删除记录" : "实验结束或暂停后可删除记录"}
                    disabled={!removableStatuses.includes(r.status)}
                    onClick={() => void removeRecord(r.id)}
                  >
                    <Trash2 size={14} />
                  </button>
                )}
              </div>
            ))
          )}
        </section>
        <section className="panel">
          <div className="panel-heading">
            <div>
              <h3>
                等待队列 <span className="count">{queue.runs?.length || 0}</span>
              </h3>
              <small className="muted">严格顺序 · 拖动调整优先级</small>
            </div>
            <div className="row">
              {targetMachines.length > 0 && (queue.runs?.length || 0) > 1 && (
                <button
                  type="button"
                  className="subtle"
                  onClick={() =>
                    setMoveModalIds(
                      (queue.runs || [])
                        .filter((item: Run) => !item.edit)
                        .slice(0, 2)
                        .map((item: Run) => item.id),
                    )
                  }
                >
                  <ArrowRightLeft size={14} />
                  批量换卡
                </button>
              )}
              <button onClick={() => action(() => api(`/api/queue/${queue.paused ? "resume" : "pause"}`, {}))}>
                {queue.paused ? <Play size={14} /> : <Pause size={14} />} {queue.paused ? "恢复队列" : "暂停队列"}
              </button>
            </div>
          </div>
          {queue.paused && <p className="warning">队列已暂停，运行中的实验继续。</p>}
          {queue.runs?.length ? (
            queue.runs.map((r: Run, i: number) => (
              <div
                className="queue-row"
                draggable
                key={r.id}
                onDragStart={() => setDrag(i)}
                onDragOver={(e) => e.preventDefault()}
                onDrop={() =>
                  action(() =>
                    api(
                      "/api/queue/order",
                      {
                        run_ids: move(queue.runs, drag, i).map((x: any) => x.id),
                        revision: queue.revision,
                      },
                      "PUT",
                    ),
                  )
                }
              >
                <GripVertical size={16} />
                <span className="queue-position">{i + 1}</span>
                <span className="mobile-queue-order">
                  {[-1, 1].map((direction) => (
                    <button
                      key={direction}
                      aria-label={`${r.display_name}${direction < 0 ? "上移" : "下移"}`}
                      disabled={i + direction < 0 || i + direction >= queue.runs.length}
                      onClick={() =>
                        action(() =>
                          api(
                            "/api/queue/order",
                            {
                              run_ids: move<Run>(queue.runs, i, i + direction).map((item: Run) => item.id),
                              revision: queue.revision,
                            },
                            "PUT",
                          ),
                        )
                      }
                    >
                      {direction < 0 ? "↑" : "↓"}
                    </button>
                  ))}
                </span>
                <strong>{r.display_name}</strong>
                <span>{r.parameters?.runtime?.gpu_count || 1} GPU</span>
                {r.edit && <span className="count">编辑中 · 暂缓启动</span>}
                {onEdit && (
                  <button
                    className="subtle"
                    disabled={!!r.edit && r.edit.owner !== queueEditorOwner()}
                    onClick={() => action(() => onEdit(r))}
                  >
                    {r.edit ? "继续修改" : "修改"}
                  </button>
                )}
                {r.edit && (
                  <button
                    className="subtle"
                    onClick={() => {
                      if (confirm("取消这项任务的修改？恢复原参数并解除暂缓；若已到队首且卡空闲可能随即启动。"))
                        void action(async () => {
                          await api(`/api/queue/${r.id}/edit`, { owner: queueEditorOwner(), confirmed: true }, "DELETE");
                          onEditClosed?.(r.id);
                        });
                    }}
                  >
                    取消修改
                  </button>
                )}

                {i > 0 && (
                  <button
                    className="subtle"
                    onClick={() =>
                      action(() =>
                        api(
                          "/api/queue/order",
                          {
                            run_ids: move<Run>(queue.runs, i, 0).map((item) => item.id),
                            revision: queue.revision,
                          },
                          "PUT",
                        ),
                      )
                    }
                  >
                    移到首位
                  </button>
                )}
                {i < queue.runs.length - 1 && (
                  <button
                    className="subtle"
                    onClick={() =>
                      action(() =>
                        api(
                          "/api/queue/order",
                          {
                            run_ids: move<Run>(queue.runs, i, queue.runs.length - 1).map((item) => item.id),
                            revision: queue.revision,
                          },
                          "PUT",
                        ),
                      )
                    }
                  >
                    移到末位
                  </button>
                )}
                {targetMachines.length > 0 && (
                  <button
                    type="button"
                    className="subtle"
                    disabled={!!r.edit}
                    title={r.edit ? "编辑中不可换卡" : "将此排队实验移动到另一台服务器"}
                    onClick={() => setMoveModalIds([r.id])}
                  >
                    <ArrowRightLeft size={13} />
                    换卡
                  </button>
                )}
                {sourceMachineName && (
                  <button
                    type="button"
                    className="subtle"
                    disabled={!!r.edit}
                    title={r.edit ? "编辑中不可启动" : "指定本机或其他服务器的 GPU 立即并行启动（支持同卡并行）"}
                    onClick={() =>
                      setParallelRun({
                        id: r.id,
                        display_name: r.display_name,
                        gpu_count: r.parameters?.runtime?.gpu_count || 1,
                      })
                    }
                  >
                    <Zap size={13} />
                    并行启动
                  </button>
                )}
                <button
                  className="subtle"
                  onClick={() =>
                    action(async () => {
                      await api(`/api/queue/${r.id}`, {}, "DELETE");
                      onEditClosed?.(r.id);
                    })
                  }
                >
                  移出
                </button>
              </div>
            ))
          ) : (
            <Empty>等待队列为空</Empty>
          )}
        </section>
      </div>
      {stop && (
        <Modal title={stopAction === "pause" ? "暂停实验？" : "停止实验？"} close={() => setStop("")}>
          <p>当前训练进程将退出并释放 GPU，不额外保存 checkpoint。最近 checkpoint 之后的进度需要重跑。</p>
          {runs.find((r) => r.id === stop)?.external && (
            <p className="warning">暂停后可在历史管理中载入续跑到编辑区。外部启动脚本的后续任务不会由工作台暂停。</p>
          )}
          {!runs.find((r) => r.id === stop)?.external && (
            <label className="check">
              <input type="checkbox" checked={pauseAlso} onChange={(e) => setPauseAlso(e.target.checked)} />
              同时暂停后续队列
            </label>
          )}
          <footer>
            <button onClick={() => setStop("")}>取消</button>
            <button
              className="danger"
              onClick={() =>
                action(async () => {
                  await api(`/api/runs/${stop}/${stopAction}`, {
                    confirmed: true,
                    pause_queue: pauseAlso,
                  });
                  setStop("");
                  notify(stopAction === "pause" ? "已请求暂停实验，正在等待进程退出" : "已请求停止实验");
                })
              }
            >
              {stopAction === "pause" ? "确认暂停" : "确认停止"}
            </button>
          </footer>
        </Modal>
      )}
      {moveModalIds && sourceMachineName && (
        <QueueMoveModal
          sourceMachine={sourceMachineName}
          runs={(queue.runs || []).map((item: Run) => ({
            id: item.id,
            display_name: item.display_name,
            gpu_count: item.parameters?.runtime?.gpu_count || 1,
            edit: item.edit,
          }))}
          initialSelectedIds={moveModalIds}
          targetMachines={targetMachines}
          onClose={() => setMoveModalIds(null)}
          onMoved={async (res) => {
            res.moved.forEach((m) => onEditClosed?.(m.source_run_id));
            await refresh();
          }}
          notify={notify}
        />
      )}
      {parallelRun && sourceMachineName && (
        <QueueParallelStartModal
          sourceMachine={sourceMachineName}
          run={parallelRun}
          onClose={() => setParallelRun(null)}
          onStarted={async () => {
            onEditClosed?.(parallelRun.id);
            await refresh();
          }}
          notify={notify}
        />
      )}
    </>
  );
}
