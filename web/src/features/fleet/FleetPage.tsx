import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, ArrowUpRight, CircuitBoard, Cloud, RefreshCw, Server, Share2, SlidersHorizontal, Trash2, Zap } from "lucide-react";
import { api } from "../../app/api";
import { remainingLabel, type ProgressTiming } from "../monitor/eta";
import { ColabDialog } from "./ColabDialog";
import { ShareLayersDialog } from "./ShareLayersDialog";
import "./fleet.css";

type Card = {
  index: number;
  model: string;
  utilization: number | null;
  used: number | null;
  total: number | null;
  processes: number;
};

type ActiveFleetRun = {
  id: string;
  display_name: string;
  matrix_label?: string;
  status: string;
  gpu_ids?: number[];
  progress?: string;
  remaining?: string;
  progress_timing?: ProgressTiming | null;
  same_gpu_eval?: boolean;
};

type Machine = {
  name: string;
  label?: string;
  note?: string;
  colab?: { session: string; accelerator: string; high_mem?: boolean } | null;
  configured?: boolean;
  error: string | null;
  cards: Card[];
  sampled_at: number | null;
  active_runs?: ActiveFleetRun[];
  queued_count?: number;
  failed_count?: number;
  queue_paused?: boolean;
  scheduler_fresh?: boolean;
  scheduler_checked_at?: number | null;
};

const occupied = (card: Card) => card.processes > 0 || (card.utilization ?? 0) > 0;
const gib = (mib: number) => (mib / 1024).toFixed(1);
const time = (stamp: number) => new Date(stamp * 1000).toLocaleTimeString("zh-CN", { hour12: false });

function meter(label: string, pct: number | null, value: string) {
  return (
    <div className="fleet-meter">
      <div>
        {label}
        <b>{value}</b>
      </div>
      <span>
        <i style={{ width: `${Math.min(100, pct ?? 0)}%` }} />
      </span>
    </div>
  );
}

export function FleetPage({
  onNavigate,
  showConfigure = true,
}: {
  onNavigate?: (machine: string, targetPage: "monitor" | "configure" | "history", runId?: string, primary?: string | null) => void;
  showConfigure?: boolean;
}) {
  const [machines, setMachines] = useState<Machine[]>([]);
  const [primary, setPrimary] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [shareOpen, setShareOpen] = useState(false);
  const [colabOpen, setColabOpen] = useState(false);
  const [releasingSession, setReleasingSession] = useState("");
  const active = useRef<AbortController | null>(null);

  const refresh = useCallback(async () => {
    if (active.current || document.hidden) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    try {
      const result = await api<{ machines: Machine[] }>("/api/fleet", {}, "POST", {
        background: true,
        signal: controller.signal,
        timeoutMs: 45000,
      });
      if (!controller.signal.aborted) {
        setMachines(result.machines || []);
        setError("");
      }
    } catch (e) {
      if (!controller.signal.aborted) setError((e as Error).message);
    } finally {
      if (active.current === controller) {
        active.current = null;
        setBusy(false);
      }
    }
  }, []);

  useEffect(() => {
    const loadMeta = () => {
      api<{ current: string; primary?: string }>("/api/machines", undefined, "GET", { background: true })
        .then((r) => setPrimary(r.primary || r.current))
        .catch(() => {});
      api<{ machines: Machine[] }>("/api/fleet", undefined, "GET", { background: true })
        .then((cached) => {
          if (cached?.machines?.length) {
            setMachines((prev) => (prev.length ? prev : cached.machines));
          }
        })
        .catch(() => {});
    };
    loadMeta();
    void refresh();
    const timer = setInterval(refresh, 20000);
    const onMachinesUpdated = () => {
      loadMeta();
      void refresh();
    };
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("machines-updated", onMachinesUpdated);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
      window.removeEventListener("machines-updated", onMachinesUpdated);
      active.current?.abort();
      active.current = null;
    };
  }, [refresh]);

  const online = error ? [] : machines.filter((m) => !m.error);
  const cards = online.flatMap((m) => m.cards);
  const free = cards.filter((c) => !occupied(c)).length;
  const totalRunning = machines.reduce((sum, m) => sum + (m.active_runs?.length ?? 0), 0);
  const totalQueued = machines.reduce((sum, m) => sum + (m.queued_count ?? 0), 0);

  const openMachine = (e: React.MouseEvent, machineName: string, targetPage: "monitor" | "configure" | "history", runId?: string) => {
    if (!onNavigate) return;
    e.preventDefault();
    onNavigate(machineName, targetPage, runId, primary);
  };

  const handleReleaseColab = async (session: string, machineName: string) => {
    if (!window.confirm(`确定释放 Colab 运行时「${session}」（${machineName}）？\n\n警告：远端 /content 中的文件将全部丢失，仅保留本地已拉取的历史缓存。`)) {
      return;
    }
    setReleasingSession(session);
    try {
      try {
        await api(`/api/colab/sessions/${encodeURIComponent(session)}/stop`, { keep_machine: false, force: false }, "POST");
      } catch (err) {
        if ((err as { status?: number }).status === 403) {
          if (!window.confirm(`${(err as Error).message}\n\n确认强制释放并丢弃正在运行/排队的实验吗？`)) {
            return;
          }
          await api(`/api/colab/sessions/${encodeURIComponent(session)}/stop`, { keep_machine: false, force: true }, "POST");
        } else {
          throw err;
        }
      }
      window.dispatchEvent(new Event("machines-updated"));
      await refresh();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setReleasingSession("");
    }
  };

  return (
    <section className="fleet">
      <header className="fleet-heading">
        <div>
          <h1>GPU 舰队总览</h1>
          <span>每 20 秒自动同步 · 聚合物理卡占用、托管实验阶段进度与各机队列</span>
        </div>
        <div className="fleet-heading-actions">
          <button type="button" onClick={() => setColabOpen(true)} title="实验性：创建或接入 Google Colab 运行时">
            <Cloud size={14} />
            Colab
          </button>
          <button type="button" onClick={() => setShareOpen(true)} title="按层选择并打包分享实验资产">
            <Share2 size={14} />
            分享
          </button>
          <button onClick={refresh} disabled={busy}>
            <RefreshCw size={15} />
            {busy ? "读取中…" : "立即刷新"}
          </button>
        </div>
      </header>
      {colabOpen && <ColabDialog onClose={() => setColabOpen(false)} onChanged={() => void refresh()} />}
      {shareOpen && <ShareLayersDialog onClose={() => setShareOpen(false)} />}

      <div className="fleet-stats">
        {[
          ["在线机器", machines.length && !error ? `${online.length} / ${machines.length}` : "—"],
          ["空闲 GPU", online.length ? free : "—"],
          ["占用 GPU", online.length ? cards.length - free : "—"],
          ["托管任务", machines.length ? `${totalRunning} 运行 · ${totalQueued} 排队` : "—"],
        ].map(([label, value]) => (
          <div key={label}>
            <span>{label}</span>
            <strong>{value}</strong>
          </div>
        ))}
      </div>

      {error && <p role="alert">总览读取失败 · {error}</p>}
      {!machines.length && busy && <p role="status">正在读取各台机器的 GPU…</p>}

      {machines.map((m) => {
        const stale = !!m.error || !!error;
        const activeRuns = m.active_runs || [];
        const queuedCount = m.queued_count || 0;
        const failedCount = m.failed_count || 0;
        const unplacedRuns = activeRuns.filter((r) => !r.gpu_ids?.length);
        const monitorHref = !primary || m.name === primary ? "/?monitor" : `/?monitor&machine=${encodeURIComponent(m.name)}`;

        return (
          <article className="fleet-host" key={m.name}>
            <header>
              <div className="fleet-symbol">
                <Server size={20} />
              </div>
              <div className="fleet-host-title">
                <h2>
                  {m.name}
                  {m.label && m.label !== m.name && <small className="fleet-host-label"> · {m.label}</small>}
                </h2>
                {m.note && <small className="fleet-host-note">{m.note}</small>}
              </div>
              {m.colab && (
                <span className="fleet-colab-chip">Colab · {m.colab.accelerator}</span>
              )}
              <span className={stale ? "fleet-off" : "fleet-on"}>{stale ? "未确认" : "在线"}</span>
              {!stale && m.scheduler_fresh === false && (
                <span className="fleet-off" title="该机尚未同步最新调度器任务清单，无法区分平台实验与外部进程">
                  调度未同步
                </span>
              )}
              {(activeRuns.length > 0 || queuedCount > 0) && (
                <span className="fleet-workload-badge">
                  <Activity size={12} /> 运行 {activeRuns.length} · 排队 {queuedCount}
                  {m.queue_paused ? "（已暂停）" : ""}
                </span>
              )}
              {failedCount > 0 && <span className="fleet-failed-badge">失败 {failedCount}</span>}
              <small>
                {m.sampled_at && (stale ? "上次成功 " : "采样于 ")}
                {m.sampled_at && time(m.sampled_at)}
              </small>
              <div className="fleet-actions">
                {m.colab && (
                  <button
                    type="button"
                    className="fleet-action-btn fleet-danger-btn"
                    disabled={releasingSession === m.colab.session}
                    onClick={() => void handleReleaseColab(m.colab!.session, m.name)}
                    aria-label={`释放 ${m.name} 运行时`}
                  >
                    <Trash2 size={13} />
                    {releasingSession === m.colab.session ? "释放中…" : "释放运行时"}
                  </button>
                )}
                {onNavigate && showConfigure && (
                  <button
                    type="button"
                    className="fleet-action-btn"
                    onClick={(e) => openMachine(e, m.name, "configure")}
                    aria-label={`在 ${m.name} 配置实验`}
                  >
                    <SlidersHorizontal size={13} />
                    去配置
                  </button>
                )}
                <a
                  href={monitorHref}
                  onClick={(e) => openMachine(e, m.name, "monitor")}
                  aria-label={`进入 ${m.name} 运行监控`}
                >
                  运行监控 <ArrowUpRight size={14} />
                </a>
              </div>
            </header>

            {m.error && (
              <details>
                <summary>未能读取机器状态</summary>
                {m.error}
              </details>
            )}
            {!stale && !m.cards.length && <p>查询成功，未发现 GPU。</p>}

            {unplacedRuns.length > 0 && (
              <div className="fleet-unplaced-runs">
                {unplacedRuns.map((run) => (
                  <button
                    key={run.id}
                    type="button"
                    className="fleet-run-chip"
                    onClick={(e) => openMachine(e, m.name, "monitor", run.id)}
                  >
                    <strong>{run.display_name}</strong>
                    <small>{run.progress || "启动中"}</small>
                  </button>
                ))}
              </div>
            )}

            <div className="fleet-cards">
              {m.cards.map((c) => {
                const cardRuns = activeRuns.filter((r) => r.gpu_ids?.includes(c.index));
                const hasSameGpuEval = cardRuns.some((r) => r.same_gpu_eval);
                const statusBadge = stale
                  ? "历史采样"
                  : cardRuns.length > 0
                    ? hasSameGpuEval
                      ? "同卡训评"
                      : "工作台运行"
                    : c.processes
                      ? m.scheduler_fresh === true
                        ? `外部进程 (${c.processes})`
                        : `${c.processes} 个进程`
                      : occupied(c)
                        ? "活动中"
                        : "空闲";

                return (
                  <section
                    className={`fleet-card ${stale ? "stale" : occupied(c) || cardRuns.length ? "occupied" : "free"}`}
                    key={c.index}
                  >
                    <div className="fleet-card-top">
                      <b>
                        <CircuitBoard size={15} />
                        GPU {c.index}
                      </b>
                      <em>{statusBadge}</em>
                    </div>
                    <p>{c.model}</p>
                    {meter("利用率", c.utilization, c.utilization === null ? "—" : c.utilization + "%")}
                    {meter(
                      "显存",
                      c.total && c.used !== null ? (100 * c.used) / c.total : null,
                      c.total === null || c.used === null ? "—" : `${gib(c.used)} / ${gib(c.total)} GiB`,
                    )}
                    {cardRuns.length > 0 && (
                      <div className="fleet-card-runs">
                        {cardRuns.map((run) => {
                          const eta = remainingLabel(run as any);
                          return (
                            <button
                              key={run.id}
                              type="button"
                              className="fleet-run-chip"
                              title={run.matrix_label ? `${run.matrix_label} (${run.display_name})` : "点击查看此实验的实时曲线与日志"}
                              onClick={(e) => openMachine(e, m.name, "monitor", run.id)}
                            >
                              <span>
                                {run.same_gpu_eval && <Zap size={11} />}
                                <strong>{run.matrix_label || run.display_name}</strong>
                              </span>
                              <small>
                                {[run.progress, eta ? `剩余 ${eta}` : ""].filter(Boolean).join(" · ") || "运行中"}
                              </small>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </section>
                );
              })}
            </div>
          </article>
        );
      })}
    </section>
  );
}
