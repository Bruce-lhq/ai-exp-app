import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowRightLeft, Bot, Pause, Play, RefreshCw, Square, X, Zap } from "lucide-react";
import { api, type Run } from "../../app/api";
import { Empty, Modal } from "../../app/ui";
import { move } from "../parameters/values";
import { remainingLabel, type ProgressTiming } from "./eta";
import { statusNames } from "./MonitorPage";
import { QueueMoveModal } from "./QueueMoveModal";
import { QueueParallelStartModal, type ParallelStartRun } from "./QueueParallelStartModal";
import { RunDetailTimeline } from "./RunDetailTimeline";

type FleetRunningItem = {
  id: string;
  machine: string;
  display_name: string;
  matrix_label?: string;
  status: string;
  gpu_ids?: number[];
  progress?: string;
  remaining?: string;
  progress_timing?: ProgressTiming | null;
  attempt_started_at?: number;
  same_gpu_eval?: boolean;
  external?: boolean;
  adopted?: boolean;
};

type FleetQueueItem = {
  id: string;
  machine: string;
  display_name: string;
  matrix_label?: string;
  gpu_count?: number;
  edit?: { owner: string };
};

type FleetQueueGroup = {
  machine: string;
  label?: string;
  paused: boolean;
  revision: number;
  runs: FleetQueueItem[];
};

type FleetMachineMeta = {
  name: string;
  label?: string;
  scheduler_fresh?: boolean;
  scheduler_checked_at?: number | null;
  running_count: number;
  queued_count: number;
};

type FleetMonitorOverview = {
  running: FleetRunningItem[];
  queues: FleetQueueGroup[];
  machines: FleetMachineMeta[];
};

type HealIncident = {
  id: string;
  machine: string;
  run_id: string;
  display_name: string;
  matrix_label?: string;
  status: string;
  tier?: string | null;
  root_cause?: string;
  summary?: string;
  new_run_id?: string;
  updated_at?: number;
};

export function FleetMonitorPage({
  notify,
  primaryMachine,
  initialSelection,
}: {
  notify: (message: string) => void;
  primaryMachine?: string;
  initialSelection?: { machine: string; runId: string } | null;
}) {
  const [overview, setOverview] = useState<FleetMonitorOverview>({ running: [], queues: [], machines: [] });
  const [machineFilter, setMachineFilter] = useState<string>("all");
  const [selected, setSelected] = useState<{ machine: string; runId: string } | null>(initialSelection || null);
  const [selectedRunDetail, setSelectedRunDetail] = useState<Run | null>(null);
  const [stopTarget, setStopTarget] = useState<{ machine: string; runId: string; action: "pause" | "stop"; external?: boolean } | null>(null);
  const [pauseAlso, setPauseAlso] = useState(false);
  const [busyRefresh, setBusyRefresh] = useState(false);
  const [healOpen, setHealOpen] = useState(false);
  const [healState, setHealState] = useState<{ enabled: boolean; incidents: HealIncident[] }>({ enabled: false, incidents: [] });
  const [moveModal, setMoveModal] = useState<{ sourceMachine: string; initialSelectedIds: string[] } | null>(null);
  const [parallelModal, setParallelModal] = useState<{ sourceMachine: string; run: ParallelStartRun } | null>(null);

  useEffect(() => {
    if (initialSelection) setSelected(initialSelection);
  }, [initialSelection?.machine, initialSelection?.runId]);

  const machineOpt = useCallback(
    (machine: string) => (primaryMachine && machine === primaryMachine ? "" : machine),
    [primaryMachine],
  );

  const loadOverview = useCallback(async () => {
    try {
      const data = await api<FleetMonitorOverview>("/api/fleet/monitor", undefined, "GET", { background: true });
      if (data && Array.isArray(data.running)) setOverview(data);
    } catch (e) {
      notify((e as Error).message);
    }
  }, [notify]);

  const loadHeal = useCallback(() => {
    api<{ config: { enabled: boolean }; incidents: HealIncident[] }>("/api/auto-heal/incidents?limit=20", undefined, "GET", { background: true })
      .then((res) => {
        if (res?.config) setHealState({ enabled: !!res.config.enabled, incidents: res.incidents || [] });
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    void loadOverview();
    loadHeal();
    const t = setInterval(() => {
      if (!document.hidden) {
        void loadOverview();
        loadHeal();
      }
    }, 4000);
    return () => clearInterval(t);
  }, [loadOverview, loadHeal]);

  useEffect(() => {
    if (!selected) {
      setSelectedRunDetail(null);
      return;
    }
    const controller = new AbortController();
    api<Run>(`/api/runs/${encodeURIComponent(selected.runId)}`, undefined, "GET", {
      background: true,
      signal: controller.signal,
      machine: machineOpt(selected.machine),
    })
      .then((run) => {
        if (!controller.signal.aborted) setSelectedRunDetail(run);
      })
      .catch(() => {
        const fallback = overview.running.find((r) => r.machine === selected.machine && r.id === selected.runId);
        if (!controller.signal.aborted && fallback) setSelectedRunDetail(fallback as unknown as Run);
      });
    return () => controller.abort();
  }, [selected?.machine, selected?.runId, machineOpt]);

  async function refreshAll() {
    setBusyRefresh(true);
    try {
      await Promise.allSettled(
        overview.machines.map((m) =>
          api("/api/connection/refresh", {}, "POST", { background: true, machine: machineOpt(m.name), timeoutMs: 12000 }),
        ),
      );
      await loadOverview();
      notify("已刷新全部服务器运行状态与队列");
    } finally {
      setBusyRefresh(false);
    }
  }

  async function queueAction(machine: string, fn: () => Promise<unknown>, okText?: string) {
    try {
      await fn();
      await loadOverview();
      if (okText) notify(`${machine} · ${okText}`);
    } catch (e) {
      notify((e as Error).message);
    }
  }

  const visibleRunning = useMemo(
    () => (machineFilter === "all" ? overview.running : overview.running.filter((r) => r.machine === machineFilter)),
    [overview.running, machineFilter],
  );

  const visibleQueues = useMemo(() => {
    const list = machineFilter === "all" ? overview.queues : overview.queues.filter((q) => q.machine === machineFilter);
    return list.filter((q) => q.runs.length > 0 || q.paused || machineFilter !== "all");
  }, [overview.queues, machineFilter]);

  const totalQueued = overview.queues.reduce((sum, q) => sum + q.runs.length, 0);
  const activeSelectedSummary = selected
    ? overview.running.find((r) => r.machine === selected.machine && r.id === selected.runId)
    : undefined;
  const activeTitle =
    activeSelectedSummary?.matrix_label ||
    selectedRunDetail?.display_name ||
    activeSelectedSummary?.display_name ||
    "未命名实验";

  return (
    <>
      <div className="page-heading">
        <div>
          <span className="eyebrow">FLEET MONITOR</span>
          <h1>全舰队运行监控</h1>
          <p>聚合全部服务器的运行中实验与等待队列；失败实验交由 AI 自愈管道静默处理。</p>
        </div>
        <div className="row" style={{ flexWrap: "wrap" }}>
          <button
            type="button"
            className={healOpen ? "primary" : ""}
            onClick={() => {
              setHealOpen((v) => !v);
              loadHeal();
            }}
          >
            <Bot size={15} />
            AI 自愈{healState.enabled ? "（已启用）" : ""}
            {healState.incidents.length > 0 && <span className="count">{healState.incidents.length}</span>}
          </button>
          <button disabled={busyRefresh} onClick={() => void refreshAll()}>
            <RefreshCw size={15} />
            {busyRefresh ? "刷新中…" : "刷新全部"}
          </button>
        </div>
      </div>

      {overview.machines.length > 1 && (
        <div className="fleet-filter-bar" role="group" aria-label="按服务器筛选">
          <button
            type="button"
            className={machineFilter === "all" ? "active" : ""}
            onClick={() => setMachineFilter("all")}
          >
            全部服务器
            <small>
              {overview.running.length} 运行 · {totalQueued} 排队
            </small>
          </button>
          {overview.machines.map((m) => (
            <button
              key={m.name}
              type="button"
              className={machineFilter === m.name ? "active" : ""}
              onClick={() => setMachineFilter(m.name)}
              title={m.scheduler_fresh === false ? "调度器尚未完成最新同步" : undefined}
            >
              {m.scheduler_fresh === false && <i className="fleet-dot-stale" aria-hidden="true" />}
              {m.name}
              <small>
                {m.running_count} / {m.queued_count}
              </small>
            </button>
          ))}
        </div>
      )}

      {healOpen && (
        <section className="panel" style={{ marginBottom: 16 }}>
          <div className="panel-heading">
            <div>
              <h3>AI 失败自动修复记录</h3>
              <small className="muted">
                {healState.enabled
                  ? "两阶段分级自愈运行中：先只读 Triage 诊断，再自动路由保守运维 / 代码修复 / 升级人工。"
                  : "当前未启用自动修复；可在右上角「工作空间设置 → AI 失败自动修复」中开启并配置本机或远程 Mac Mini 的 Claude Code 命令。"}
              </small>
            </div>
            <button className="icon" aria-label="关闭自愈记录" onClick={() => setHealOpen(false)}>
              <X size={16} />
            </button>
          </div>
          {!healState.incidents.length ? (
            <Empty>暂无失败自愈记录。</Empty>
          ) : (
            <div className="heal-incident-list">
              {healState.incidents.map((inc) => (
                <div key={inc.id} className="heal-incident-row">
                  <div>
                    <strong>
                      <span className="machine-tag">{inc.machine}</span> {inc.matrix_label || inc.display_name}
                    </strong>
                    <small className="muted">
                      {inc.tier ? `分级: ${inc.tier}` : "诊断中"}
                      {inc.root_cause ? ` · ${inc.root_cause}` : ""}
                      {inc.summary ? ` · ${inc.summary}` : ""}
                    </small>
                  </div>
                  <span className={`status ${inc.status === "requeued" ? "completed" : inc.status === "escalated" ? "failed" : "running"}`}>
                    {inc.status === "requeued" ? "已自动重挂" : inc.status === "escalated" ? "已升级人工" : inc.status}
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {selected && (
        <section className="panel run-detail" style={{ marginBottom: 16 }}>
          <div className="panel-heading">
            <div>
              <h3>
                <span className="machine-tag">{selected.machine}</span> {activeTitle}
              </h3>
              {activeSelectedSummary?.matrix_label &&
                activeSelectedSummary.display_name &&
                activeSelectedSummary.display_name !== activeSelectedSummary.matrix_label &&
                activeSelectedSummary.display_name !== selected.runId && (
                  <small className="muted">{activeSelectedSummary.display_name}</small>
                )}
            </div>
            <div className="row">
              {["running", "starting"].includes(activeSelectedSummary?.status || selectedRunDetail?.status || "") && (
                <>
                  <button
                    onClick={() => {
                      setPauseAlso(false);
                      setStopTarget({ machine: selected.machine, runId: selected.runId, action: "pause" });
                    }}
                  >
                    <Pause size={14} />
                    暂停实验
                  </button>
                  <button
                    className="danger"
                    onClick={() => {
                      setPauseAlso(false);
                      setStopTarget({ machine: selected.machine, runId: selected.runId, action: "stop" });
                    }}
                  >
                    <Square size={14} />
                    停止实验
                  </button>
                </>
              )}
              <button className="icon" aria-label="收起实验详情" onClick={() => setSelected(null)}>
                <X size={16} />
              </button>
            </div>
          </div>
          {selectedRunDetail ? (
            <RunDetailTimeline
              key={`${selected.machine}:${selected.runId}`}
              run={selectedRunDetail}
              runs={[]}
              position={0}
              machine={machineOpt(selected.machine)}
            />
          ) : (
            <p>正在读取 {selected.machine} 上的实验详情与日志…</p>
          )}
        </section>
      )}

      <div className="monitor-grid">
        <section className="panel">
          <div className="panel-heading">
            <div className="row">
              <h3>运行中实验</h3>
              <span className="count">{visibleRunning.length}</span>
            </div>
            <small className="muted">点击任意实验查看阶段曲线与实时日志</small>
          </div>
          {!visibleRunning.length ? (
            <Empty>当前没有正在运行的实验。</Empty>
          ) : (
            visibleRunning.map((r) => {
              const isSelected = selected?.machine === r.machine && selected?.runId === r.id;
              const eta = remainingLabel(r as unknown as Run);
              const primaryTitle = r.matrix_label || r.display_name;
              return (
                <div className="run-entry" key={`${r.machine}:${r.id}`}>
                  <button
                    className={`run-row ${isSelected ? "selected" : ""}`}
                    onClick={() => {
                      setSelected({ machine: r.machine, runId: r.id });
                      requestAnimationFrame(() => document.querySelector(".run-detail")?.scrollIntoView({ block: "start" }));
                    }}
                  >
                    <span>
                      <strong>
                        <span className="machine-tag">{r.machine}</span>
                        {r.same_gpu_eval && <Zap size={12} style={{ verticalAlign: "middle", marginRight: 4 }} />}
                        {primaryTitle}
                      </strong>
                      <small>
                        {r.gpu_ids?.length ? `GPU ${r.gpu_ids.join(", ")}` : "等待分配"}
                        {r.progress && !r.progress_timing?.bar ? ` · ${r.progress}` : ""}
                        {eta ? ` · 剩余 ${eta}` : ""}
                        {r.matrix_label && r.display_name !== r.matrix_label ? ` · ${r.display_name}` : ""}
                      </small>
                    </span>
                    <span className={`status ${r.status}`}>{statusNames[r.status] || r.status}</span>
                  </button>
                </div>
              );
            })
          )}
        </section>

        <section className="panel">
          <div className="panel-heading">
            <div>
              <h3>
                等待队列 <span className="count">{visibleQueues.reduce((s, q) => s + q.runs.length, 0)}</span>
              </h3>
              <small className="muted">按服务器分组 · 直接调整顺序或暂停</small>
            </div>
          </div>
          {!visibleQueues.length ? (
            <Empty>全部服务器等待队列为空</Empty>
          ) : (
            visibleQueues.map((group) => {
              const opts = { machine: machineOpt(group.machine) };
              return (
                <div key={group.machine} className="fleet-queue-group">
                  <div className="fleet-queue-group-header">
                    <strong>
                      <span className="machine-tag">{group.machine}</span> 等待队列 ({group.runs.length})
                    </strong>
                    <div className="row">
                      {overview.machines.length > 1 && group.runs.length > 1 && (
                        <button
                          type="button"
                          className="subtle"
                          onClick={() =>
                            setMoveModal({
                              sourceMachine: group.machine,
                              initialSelectedIds: group.runs.slice(0, Math.min(2, group.runs.length)).map((item) => item.id),
                            })
                          }
                        >
                          <ArrowRightLeft size={13} />
                          批量换卡
                        </button>
                      )}
                      <button
                        type="button"
                        className="subtle"
                        onClick={() =>
                          void queueAction(
                            group.machine,
                            () => api(`/api/queue/${group.paused ? "resume" : "pause"}`, {}, "POST", opts),
                            group.paused ? "已恢复队列" : "已暂停队列",
                          )
                        }
                      >
                        {group.paused ? <Play size={13} /> : <Pause size={13} />}
                        {group.paused ? "恢复队列" : "暂停队列"}
                      </button>
                    </div>
                  </div>
                  {group.paused && <p className="warning">该机队列已暂停，运行中的实验继续。</p>}
                  {!group.runs.length ? (
                    <p className="muted" style={{ fontSize: 12, padding: "6px 0" }}>
                      队列为空
                    </p>
                  ) : (
                    group.runs.map((r, i) => (
                      <div className="queue-row" key={`${group.machine}:${r.id}`}>
                        <span className="queue-position">{i + 1}</span>
                        <div style={{ flex: 1, minWidth: 0 }}>
                          <strong style={{ display: "block", overflowWrap: "anywhere" }}>
                            {r.matrix_label || r.display_name}
                          </strong>
                          {r.matrix_label && r.display_name !== r.matrix_label && (
                            <small className="muted">{r.display_name}</small>
                          )}
                        </div>
                        <span>{r.gpu_count || 1} GPU</span>
                        <button
                          type="button"
                          className="subtle"
                          disabled={!!r.edit}
                          title={r.edit ? "编辑中不可启动" : "指定本机或其他服务器的 GPU 立即并行启动（支持同卡并行）"}
                          onClick={() =>
                            setParallelModal({
                              sourceMachine: group.machine,
                              run: {
                                id: r.id,
                                display_name: r.display_name,
                                matrix_label: r.matrix_label,
                                gpu_count: r.gpu_count || 1,
                              },
                            })
                          }
                        >
                          <Zap size={13} />
                          并行启动
                        </button>
                        {i > 0 && (
                          <button
                            className="subtle"
                            onClick={() =>
                              void queueAction(
                                group.machine,
                                () =>
                                  api(
                                    "/api/queue/order",
                                    {
                                      run_ids: move(group.runs, i, 0).map((item) => item.id),
                                      revision: group.revision,
                                    },
                                    "PUT",
                                    opts,
                                  ),
                                "已移到首位",
                              )
                            }
                          >
                            置顶
                          </button>
                        )}
                        {overview.machines.length > 1 && (
                          <button
                            type="button"
                            className="subtle"
                            disabled={!!r.edit}
                            title={r.edit ? "编辑中不可换卡" : "将此排队实验移动到另一台服务器"}
                            onClick={() =>
                              setMoveModal({
                                sourceMachine: group.machine,
                                initialSelectedIds: [r.id],
                              })
                            }
                          >
                            <ArrowRightLeft size={13} />
                            换卡
                          </button>
                        )}
                        <button
                          className="subtle"
                          onClick={() =>
                            void queueAction(
                              group.machine,
                              () => api(`/api/queue/${encodeURIComponent(r.id)}`, {}, "DELETE", opts),
                              "已移出队列",
                            )
                          }
                        >
                          移出
                        </button>
                      </div>
                    ))
                  )}
                </div>
              );
            })
          )}
        </section>
      </div>

      {stopTarget && (
        <Modal title={stopTarget.action === "pause" ? "暂停实验？" : "停止实验？"} close={() => setStopTarget(null)}>
          <p>
            将在 <strong>{stopTarget.machine}</strong> 上退出当前训练进程并释放 GPU。
          </p>
          <label className="check">
            <input type="checkbox" checked={pauseAlso} onChange={(e) => setPauseAlso(e.target.checked)} />
            同时暂停该机后续队列
          </label>
          <footer>
            <button onClick={() => setStopTarget(null)}>取消</button>
            <button
              className="danger"
              onClick={() =>
                void queueAction(
                  stopTarget.machine,
                  async () => {
                    await api(
                      `/api/runs/${encodeURIComponent(stopTarget.runId)}/${stopTarget.action}`,
                      { confirmed: true, pause_queue: pauseAlso },
                      "POST",
                      { machine: machineOpt(stopTarget.machine) },
                    );
                    setStopTarget(null);
                  },
                  stopTarget.action === "pause" ? "已请求暂停实验" : "已请求停止实验",
                )
              }
            >
              {stopTarget.action === "pause" ? "确认暂停" : "确认停止"}
            </button>
          </footer>
        </Modal>
      )}
      {moveModal && (
        <QueueMoveModal
          sourceMachine={moveModal.sourceMachine}
          runs={overview.queues.find((q) => q.machine === moveModal.sourceMachine)?.runs || []}
          initialSelectedIds={moveModal.initialSelectedIds}
          targetMachines={overview.machines.filter((m) => m.name !== moveModal.sourceMachine)}
          onClose={() => setMoveModal(null)}
          onMoved={() => loadOverview()}
          notify={notify}
        />
      )}
      {parallelModal && (
        <QueueParallelStartModal
          sourceMachine={parallelModal.sourceMachine}
          run={parallelModal.run}
          onClose={() => setParallelModal(null)}
          onStarted={() => loadOverview()}
          notify={notify}
        />
      )}
    </>
  );
}
