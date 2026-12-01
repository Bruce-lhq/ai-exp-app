import { machineStorage, runLocation, setActiveMachine, useActiveMachine } from "./machine";
import { useWorkbenchMode } from "./mode";
import { useEffect, useState, useRef } from "react";
import { FleetPage } from "../features/fleet/FleetPage";
import { LayoutDashboard } from "lucide-react";
import { MachineControls } from "./MachineControls";
import { WorkspaceSync } from "./WorkspaceSync";
import { VersionLabel } from "./VersionLabel";
import {
  SlidersHorizontal,
  Activity,
  Archive,
  Grid2X2,
  ChartNoAxesCombined,
  Check,
  X,
  Bell,
  Settings,
} from "lucide-react";
import { useTheme, type ThemeMode } from "./theme";
import { api, type Parameters } from "./api";
import { enableSystemNotifications } from "./notifications";
import { QueueTaskEditor } from "../features/parameters/QueueTaskEditor";
import { queueEditorOwner, type QueueEditRun } from "../features/parameters/queueEdit";
import { ParameterPage } from "../features/parameters/ParameterPage";
import { SubmissionStatus } from "../features/parameters/SubmissionStatus";
import { MonitorPage } from "../features/monitor/MonitorPage";
import { FleetMonitorPage } from "../features/monitor/FleetMonitorPage";
import { HistoryPage } from "../features/history/HistoryPage";
import { AnalysisPage } from "../features/analysis/AnalysisPage";
import { MatrixPage } from "../features/matrix/MatrixPage";
import { LocalSettingsDialog, type SettingsResponse } from "./LocalSettings";

const ALL_NAV = [
  { id: "home", name: "首页", icon: LayoutDashboard },
  { id: "configure", name: "配置实验", icon: SlidersHorizontal },
  { id: "monitor", name: "运行监控", icon: Activity },
  { id: "history", name: "历史管理", icon: Archive },
  { id: "analysis", name: "画图与列表", icon: ChartNoAxesCombined },
  { id: "matrix", name: "Matrix", icon: Grid2X2 },
];

function initialPageFromUrl(): string {
  const query = new URLSearchParams(location.search);
  if (query.has("run") || query.has("monitor")) return "monitor";
  if (query.has("matrix")) return "matrix";
  const explicit = query.get("page");
  if (explicit && ALL_NAV.some((n) => n.id === explicit)) return explicit;
  return "home";
}

export default function App() {
  const [theme, setTheme] = useTheme();
  const activeMachine = useActiveMachine();
  const { mode, currentId: modeId, modes, switchMode } = useWorkbenchMode();
  const [primaryMachine, setPrimaryMachine] = useState("");
  const [multiMachine, setMultiMachine] = useState(false);
  const [page, setPage] = useState(initialPageFromUrl);
  const [targetRunId, setTargetRunId] = useState<string | undefined>(
    () => new URLSearchParams(location.search).get("run") || undefined,
  );
  const [fleetMonitorSelection, setFleetMonitorSelection] = useState<{ machine: string; runId: string } | null>(null);
  const [message, setMessage] = useState("");
  const [connection, setConnection] = useState<any>({ connected: false });
  const [historical, setHistorical] = useState<Parameters | null>(null);

  useEffect(() => {
    const loadMachineInfo = () => {
      api<{ current: string; primary?: string; names: string[] }>("/api/machines", undefined, "GET", { background: true })
        .then((res) => {
          setPrimaryMachine(res.primary || res.current || "");
          setMultiMachine((res.names?.length ?? 0) > 1);
        })
        .catch(() => {});
    };
    loadMachineInfo();
    window.addEventListener("machines-updated", loadMachineInfo);
    return () => window.removeEventListener("machines-updated", loadMachineInfo);
  }, []);

  // Keep URL query parameters cleanly aligned with the current page without leaking stale ?monitor or ?run.
  useEffect(() => {
    const url = new URL(location.href);
    url.searchParams.delete("matrix");
    url.searchParams.delete("monitor");
    url.searchParams.delete("page");
    if (page !== "monitor") {
      url.searchParams.delete("run");
    }
    if (page === "matrix") {
      url.searchParams.set("matrix", "");
    } else if (page === "monitor") {
      if (targetRunId) url.searchParams.set("run", targetRunId);
      else url.searchParams.set("monitor", "");
    } else if (page !== "home") {
      url.searchParams.set("page", page);
    }
    if (url.href !== location.href) history.replaceState(history.state, "", url);
  }, [page, targetRunId, activeMachine]);

  const [queueEdit, setQueueEdit] = useState<QueueEditRun | null>(null);
  const [loading, setLoading] = useState(0);
  const [configureVisited, setConfigureVisited] = useState(false);
  const [localSettings, setLocalSettings] = useState<SettingsResponse | null>(null);

  useEffect(() => {
    setQueueEdit(null);
    setConfigureVisited(false);
  }, [activeMachine]);

  useEffect(() => {
    if (page === "configure" && !queueEdit) setConfigureVisited(true);
  }, [page, queueEdit]);

  const [notices, setNotices] = useState<any[]>([]),
    [noticeOpen, setNoticeOpen] = useState(false);
  const seen = useRef(new Set<string>());
  const notify = (m: string) => setMessage(m);

  useEffect(() => {
    api<SettingsResponse>("/api/settings/local")
      .then((settings) => {
        if (settings.configured === false) setLocalSettings(settings);
      })
      .catch((error) => notify(error.message));
  }, []);

  useEffect(() => {
    const endpoint = multiMachine ? "/api/fleet/notifications" : "/api/notifications";
    const poll = () =>
      api<any[]>(endpoint, undefined, "GET", { background: true })
        .then((list) => {
          if (!Array.isArray(list)) return;
          const active = list.filter((n) => !n.read);
          setNotices(active);
          let hasNew = false;
          for (const n of active) {
            if (seen.current.has(n.id)) continue;
            seen.current.add(n.id);
            hasNew = true;
          }
          if (hasNew) {
            setNoticeOpen(true);
          }
        })
        .catch(() => {});
    poll();
    const t = setInterval(poll, 10000);
    return () => clearInterval(t);
  }, [multiMachine]);

  useEffect(() => {
    const handler = (event: Event) =>
      setLoading((value) => Math.max(0, value + Number((event as CustomEvent).detail || 0)));
    window.addEventListener("ai-exp-loading", handler);
    return () => window.removeEventListener("ai-exp-loading", handler);
  }, []);

  useEffect(() => {
    const check = () =>
      api("/api/connection")
        .then(setConnection)
        .catch(() => setConnection({ connected: false, error: "无法读取本地工作台的监控状态" }));
    check();
    const t = setInterval(check, 10000);
    return () => clearInterval(t);
  }, [activeMachine]);

  useEffect(() => {
    if (!message) return;
    const t = setTimeout(() => setMessage(""), 7000);
    return () => clearTimeout(t);
  }, [message]);

  const navById = new Map(ALL_NAV.map((item) => [item.id, item]));
  const visibleNavIds = [...mode.pages];
  if (!visibleNavIds.includes(page) && navById.has(page)) {
    visibleNavIds.push(page);
  }
  const nav = visibleNavIds.map((id) => navById.get(id)!).filter(Boolean);

  const openMachinePage = (
    machineName: string,
    targetPage: "monitor" | "configure" | "history",
    runId?: string,
    knownPrimary?: string | null,
  ) => {
    setActiveMachine(machineName, knownPrimary ?? primaryMachine);
    setTargetRunId(runId);
    if (targetPage === "monitor" && runId) {
      setFleetMonitorSelection({ machine: machineName, runId });
    } else if (targetPage === "monitor") {
      setFleetMonitorSelection(null);
    }
    setPage(targetPage);
  };

  const machineKey = activeMachine || "__primary__";
  const isFleetOnlyMode = mode.monitor_focus === "timeline" && !mode.pages.includes("configure");
  const isGlobalPage = isFleetOnlyMode || page === "home" || page === "matrix";

  return (
    <div className="app">
      <aside className="sidebar">
        <a
          className="brand"
          href="#"
          onClick={(e) => {
            e.preventDefault();
            setTargetRunId(undefined);
            setPage("home");
          }}
        >
          <span>
            <img src="/icons/logo-transparent.png" alt="AI Experiment" width="37" height="37" />
          </span>
          <div>
            实验工作台<small>AI EXPERIMENTS</small>
          </div>
        </a>

        <div className="mode-switcher" role="group" aria-label="实验模式">
          {modes.map((m) => (
            <button
              key={m.id}
              type="button"
              className={modeId === m.id ? "active" : ""}
              aria-pressed={modeId === m.id}
              title={m.description || m.label}
              onClick={() => {
                void switchMode(m.id);
                if (!m.pages.includes(page)) {
                  setTargetRunId(undefined);
                  setPage("home");
                }
              }}
            >
              {m.label}
            </button>
          ))}
        </div>

        <nav aria-label="工作区">
          {nav.map((n) => (
            <button
              key={n.id}
              className={page === n.id ? "active" : ""}
              aria-current={page === n.id ? "page" : undefined}
              onClick={() => {
                if (n.id !== "monitor") setTargetRunId(undefined);
                setPage(n.id);
              }}
            >
              <n.icon size={19} />
              {n.name}
            </button>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <span className="local-mark">LOCAL WORKSPACE</span>
          <p>
            代码快照 · 参数留存
            <br />
            实验与结果，一处管理
          </p>
          <div className="version">
            AI Experiment <VersionLabel />
          </div>
        </div>
      </aside>
      <div className="workspace">
        <header className="topbar">
          <span>
            工作空间 <span className="breadcrumb">/</span>{" "}
            {ALL_NAV.find((n) => n.id === page)?.name}
            {isGlobalPage && multiMachine && <small className="global-scope-pill">全舰队聚合</small>}
          </span>
          <div className="row">
            <MachineControls notify={notify} matrixOpen={page === "matrix"} hideSelector={isFleetOnlyMode} />
            {!isFleetOnlyMode && <WorkspaceSync notify={notify} />}
            <select
              className="theme-selector"
              aria-label="外观模式"
              value={theme}
              onChange={(event) => setTheme(event.target.value as ThemeMode)}
            >
              <option value="system">跟随系统</option>
              <option value="light">浅色</option>
              <option value="dark">深色</option>
            </select>
            <button
              className="icon"
              title="工作空间设置"
              aria-label="工作空间设置"
              onClick={async () => {
                try {
                  setLocalSettings(await api<SettingsResponse>("/api/settings/local"));
                } catch (error) {
                  notify((error as Error).message);
                }
              }}
            >
              <Settings size={17} />
            </button>
            {!isFleetOnlyMode && (
              <span
                title={
                  connection.error ||
                  (connection.connected ? "最近一次监控读取成功，不代表新实验已提交" : "尚未确认 GPU 状态")
                }
                className="connection"
              >
                <i className={connection.connected ? "online" : ""} />
                {connection.connected
                  ? `状态读取成功${connection.last_checked ? ` · ${new Date(connection.last_checked * 1000).toLocaleTimeString()}` : ""}`
                  : "GPU 状态未确认"}
              </span>
            )}
            <button
              className="icon"
              title="实验通知"
              aria-label="实验通知"
              onClick={() => setNoticeOpen(!noticeOpen)}
            >
              <Bell size={17} />
              {notices.filter((n) => !n.read).length > 0 && (
                <span className="count">{notices.filter((n) => !n.read).length}</span>
              )}
            </button>
          </div>
        </header>
        {!isGlobalPage && !connection.connected && connection.error && (
          <p className="connection-warning" role="status">
            {connection.error}。恢复后自动重连；训练不会因此中断。
          </p>
        )}
        {noticeOpen && (
          <section className="panel notifications" aria-label="实验通知列表">
            <div className="panel-heading">
              <h3>实验通知{multiMachine ? "（全部服务器）" : ""}</h3>
              <div className="row" style={{ gap: 6 }}>
                {notices.length > 0 && (
                  <>
                    <button
                      type="button"
                      className="subtle"
                      onClick={async () => {
                        try {
                          if (multiMachine) {
                            await api("/api/fleet/notifications/clear", {});
                          } else {
                            await api("/api/notifications/clear", {});
                          }
                          setNotices([]);
                          setNoticeOpen(false);
                        } catch (e) {
                          notify((e as Error).message);
                        }
                      }}
                    >
                      全部已读
                    </button>
                    <button
                      type="button"
                      className="subtle"
                      onClick={() => setNoticeOpen(false)}
                    >
                      全部未读
                    </button>
                  </>
                )}
                <button
                  type="button"
                  onClick={async () => {
                    try {
                      notify(await enableSystemNotifications());
                    } catch (e) {
                      notify((e as Error).message);
                    }
                  }}
                >
                  启用系统通知
                </button>
              </div>
            </div>
            {notices.length ? (
              <div className="notification-list">
                {notices.map((n) => {
                  const dismissNotice = async () => {
                    try {
                      if (n.machine) {
                        await api("/api/fleet/notifications/delete", {
                          machine: n.machine,
                          notification_id: n.notification_id || n.id,
                        });
                      } else {
                        await api(`/api/notifications/${n.id}/delete`, {});
                      }
                    } catch {
                      // Fallback to /read for older or mocked endpoints.
                      try {
                        if (n.machine) {
                          await api("/api/fleet/notifications/read", {
                            machine: n.machine,
                            notification_id: n.notification_id || n.id,
                          });
                        } else {
                          await api(`/api/notifications/${n.id}/read`, {});
                        }
                      } catch (e) {
                        notify((e as Error).message);
                        return false;
                      }
                    }
                    setNotices((ns) => {
                      const next = ns.filter((x) => x.id !== n.id);
                      if (!next.length) setNoticeOpen(false);
                      return next;
                    });
                    return true;
                  };
                  return (
                    <div className="notification-item" key={n.id}>
                      <button
                        type="button"
                        className="notification-body"
                        onClick={async () => {
                          await dismissNotice();
                          if (n.machine) {
                            setActiveMachine(n.machine, primaryMachine);
                            if (n.run_id) setFleetMonitorSelection({ machine: n.machine, runId: n.run_id });
                          } else if (n.run_id) {
                            history.replaceState(null, "", runLocation(n.run_id));
                          }
                          setTargetRunId(n.run_id);
                          setPage("monitor");
                          setNoticeOpen(false);
                        }}
                      >
                        <strong>
                          {n.machine ? `[${n.machine}] ` : ""}
                          {n.title}
                        </strong>
                        <small>{n.body}</small>
                      </button>
                      <div className="notification-actions">
                        <button
                          type="button"
                          className="subtle"
                          onClick={() => void dismissNotice()}
                        >
                          已读
                        </button>
                        <button
                          type="button"
                          className="subtle"
                          onClick={() => setNoticeOpen(false)}
                        >
                          未读
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="empty">暂无实验通知</p>
            )}
          </section>
        )}
        <SubmissionStatus />
        <main>
          {page === "home" && <FleetPage onNavigate={openMachinePage} showConfigure={!isFleetOnlyMode} />}
          {((page === "configure" && !queueEdit) || configureVisited) && (
            <div key={`conf-${machineKey}`} hidden={page !== "configure" || !!queueEdit}>
              <ParameterPage
                notify={notify}
                historical={historical}
                onHistoricalLoaded={() => setHistorical(null)}
              />
            </div>
          )}
          {queueEdit && (
            <div hidden={page !== "configure"}>
              <QueueTaskEditor
                key={queueEdit.id + queueEdit.edit.token}
                run={queueEdit}
                notify={notify}
                done={() => {
                  setQueueEdit(null);
                  setPage("monitor");
                }}
              />
            </div>
          )}
          {page === "monitor" && (
            isFleetOnlyMode ? (
              <FleetMonitorPage
                notify={notify}
                primaryMachine={primaryMachine}
                initialSelection={fleetMonitorSelection}
              />
            ) : (
              <MonitorPage
                key={`mon-${machineKey}`}
                notify={notify}
                modeFocus={mode.monitor_focus}
                initialRunId={targetRunId}
                onEditClosed={(id) => {
                  if (queueEdit?.id === id) setQueueEdit(null);
                }}
                onEdit={async (run) => {
                  if (queueEdit && queueEdit.id !== run.id) throw new Error("请先保存或取消正在编辑的队列任务");
                  const value = await api<QueueEditRun>(`/api/queue/${run.id}/edit`, { owner: queueEditorOwner() });
                  setQueueEdit(value);
                  setPage("configure");
                }}
              />
            )
          )}{" "}
          {page === "history" && (
            <HistoryPage
              key={`hist-${machineKey}`}
              notify={notify}
              onOpenRun={(id) => {
                setTargetRunId(id);
                setPage("monitor");
              }}
              onOpenSelection={(target, ids) => {
                machineStorage.setItem(
                  target === "analysis" ? "analysis.ids" : "monitor.comparisons",
                  JSON.stringify(ids),
                );
                setPage(target);
              }}
              onLoad={(p) => {
                if (queueEdit) {
                  notify("请先保存或取消队列修改，再载入历史参数");
                  setPage("configure");
                  return;
                }
                setHistorical(p);
                setPage("configure");
              }}
            />
          )}
          {page === "analysis" && <AnalysisPage key={`ana-${machineKey}`} notify={notify} />}
          {page === "matrix" && (
            <MatrixPage
              notify={notify}
              onOpenRun={(machineName, runId) => openMachinePage(machineName, "monitor", runId)}
            />
          )}
        </main>
      </div>
      {message && (
        <div role="status" className="toast">
          <Check size={17} />
          <span>{message}</span>
          <button className="icon" aria-label="关闭提醒" onClick={() => setMessage("")}>
            <X size={16} />
          </button>
        </div>
      )}
      {localSettings && (
        <LocalSettingsDialog
          initial={localSettings.local_settings}
          firstRun={!localSettings.configured}
          close={() => setLocalSettings(null)}
          notify={notify}
        />
      )}
      {page !== "analysis" && loading > 0 && (
        <div className="loading-overlay" role="status" aria-label="正在加载">
          <span className="spinner" /> 正在加载…
        </div>
      )}
    </div>
  );
}
