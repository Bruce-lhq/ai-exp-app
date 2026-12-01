import { useEffect, useState } from "react";
import {
  Download,
  FolderInput,
  RefreshCw,
  Archive,
  Trash2,
  GripVertical,
} from "lucide-react";
import { api, machinePath, items, type Parameters } from "../../app/api";
import { DirectoryPicker, Empty, Modal } from "../../app/ui";
import { statusNames } from "../monitor/MonitorPage";
import { StorageSummary } from "./StorageSummary";
export function HistoryPage({
  notify,
  onLoad,
  onOpenSelection,
  onOpenRun,
}: {
  notify: (s: string) => void;
  onLoad: (p: Parameters) => void;
  onOpenSelection: (page: "analysis" | "monitor", ids: string[]) => void;
  onOpenRun: (id: string) => void;
}) {
  const [history, setHistory] = useState<any[]>([]),
    [source, setSource] = useState(""),
    [filter, setFilter] = useState(""),
    [archived, setArchived] = useState(false),
    [deletion, setDeletion] = useState<any>(null),
    [selected, setSelected] = useState<string[]>([]);
  const [settings, setSettings] = useState({ remote_import_root: "/", local_import_root: "~/gpu_downloads/" });
  const [loadError, setLoadError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [dragged, setDragged] = useState<string | null>(null);
  useEffect(() => {
    api("/api/settings/local").then((value: any) => { if (value.local_settings) setSettings(value.local_settings); }).catch((e) => notify(e.message));
  }, [source]);
  async function refresh() {
    const next = items(await api("/api/history"));
    setHistory(next);
    setLoaded(true);
    setLoadError("");
    const available = new Set(next.map((item: any) => item.id));
    setSelected((current) => current.filter((id) => available.has(id)));
  }
  useEffect(() => {
    refresh().catch((e) => setLoadError(e.message));
    const synced = () => refresh().catch((e) => setLoadError(e.message));
    const t = setInterval(synced, 10000);
    window.addEventListener("workspace-sync-changed", synced);
    return () => { clearInterval(t); window.removeEventListener("workspace-sync-changed", synced); };
  }, []);
  async function action(fn: () => Promise<unknown>) {
    try {
      await fn();
      await refresh();
    } catch (e) {
      notify((e as Error).message);
    }
  }
  async function previewDeletion(scope: "local" | "remote") {
    const target = deletion;
    if (!target || target.loading) return;
    setDeletion({ ...target, loading: true, error: "" });
    try {
      const preview = await api(`/api/history/${target.id}/delete-preview`, { scope });
      setDeletion((current: any) => current?.id === target.id
        ? { ...current, ...preview, scope, loading: false } : current);
    } catch (error) {
      setDeletion((current: any) => current?.id === target.id
        ? { ...current, loading: false, error: (error as Error).message } : current);
    }
  }
  async function confirmDeletion() {
    const target = deletion;
    if (!target?.confirmation_token || target.loading) return;
    setDeletion({ ...target, loading: true, error: "" });
    await action(async () => {
      try {
        await api(`/api/history/${target.id}/delete-confirm`, {
          confirmation_token: target.confirmation_token,
        });
        setDeletion(null);
        notify(target.scope === "remote" ? "云端目录已删除，本地缓存保留" : "本地缓存已删除，原始实验目录保留");
      } catch (error) {
        setDeletion((current: any) => current?.id === target.id
          ? { ...current, loading: false, error: (error as Error).message } : current);
        throw error;
      }
    });
  }
  async function reorderHistory(targetId: string) {
    if (!dragged || dragged === targetId) return;
    const previous = history;
    const next = [...history];
    const from = next.findIndex((h) => h.id === dragged);
    const to = next.findIndex((h) => h.id === targetId);
    if (from < 0 || to < 0) return;
    next.splice(to, 0, next.splice(from, 1)[0]);
    setDragged(null);
    setHistory(next);
    try {
      await api('/api/history/order', {ids:next.map((h) => h.id)});
      window.dispatchEvent(new Event('history-order-changed'));
    } catch (error) {
      setHistory(previous);
      notify((error as Error).message);
      void refresh().catch((e) => setLoadError(e.message));
    }
  }
  const shown = history.filter(
    (h) =>
      (archived || h.visibility !== "archived") &&
      `${h.name || h.display_name} ${(h.tags || []).join(" ")} ${h.notes || ""}`
        .toLowerCase()
        .includes(filter.toLowerCase()),
  );
  const allShownSelected = shown.length > 0 && shown.every((h) => selected.includes(h.id));
  return (
    <>
      {loadError && <div className="warning" role="alert">{loadError} 已显示的数据会保留，连接恢复后自动重试。</div>}
      <div className="page-heading history-heading">
        <div>
          <span className="eyebrow">EXPERIMENT ARCHIVE</span>
          <h1>历史管理</h1>
          <p>平台实验开始运行后自动加入历史并同步到本地。已有实验可手动导入。</p>
        </div>
        <StorageSummary />
        <div className="row">
          <button onClick={() => setSource("local")}>
            <FolderInput size={16} />
            从本地导入
          </button>
          <button className="primary" onClick={() => setSource("remote")}>
            <FolderInput size={16} />
            从云端导入
          </button>
          <button onClick={() => action(async () => { const result = await api("/api/history/sync-running", {}, "POST"); notify(`已更新 ${result.count || 0} 个正在运行的实验`); })}>
            <RefreshCw size={16} />
            拉取正在运行实验
          </button>
        </div>
      </div>
      <section className="panel">
        <div className="toolbar">
          <input
            placeholder="搜索实验名称、标签或备注"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
          <label className="check">
            <input
              type="checkbox"
              checked={archived}
              onChange={(e) => setArchived(e.target.checked)}
            />
            显示已归档
          </label>
          <button onClick={() => action(async () => {
            const result = await api("/api/history/refresh", {});
            notify(result.warnings?.length ? result.warnings.join("；") : "历史缓存已更新");
          })}>
            <RefreshCw size={14} />
            刷新
          </button>
          {selected.length > 0 && (
            <>
            <button
              onClick={() => {
                const a = document.createElement("a");
                a.href = machinePath(`/api/history/export?${new URLSearchParams(selected.map(id => ["ids", id]))}`);
                a.click();
              }}
            >
              <Download size={14} />
              导出所选 ({selected.length})
            </button>
            <button onClick={() => onOpenSelection("analysis", history.filter(h => selected.includes(h.id)).map(h => h.id))}>画图与列表</button>
            <button onClick={() => onOpenSelection("monitor", history.filter(h => selected.includes(h.id)).map(h => h.id))}>运行监控</button>
            </>
          )}
          <button onClick={() => setSelected(allShownSelected
            ? selected.filter((id) => !shown.some((h) => h.id === id))
            : [...new Set([...selected, ...shown.map((h) => h.id)])])}>
            {allShownSelected ? "取消全选" : "全选历史"}
          </button>
        </div>
        {!loaded ? (
          <Empty>{loadError ? "历史数据尚未加载，请恢复连接后重试。" : "正在读取已有历史…"}</Empty>
        ) : !shown.length ? (
          <Empty>
            <Archive size={30} />
            <h3>还没有历史实验</h3>
            <p>从目录导入日志、指标和参数，即可离线查看与比较。</p>
          </Empty>
        ) : (
          <div className="history-list">
            {shown.map((h) => (
              <article className="history-card" key={h.id}
                onDragOver={(e) => { if (dragged) e.preventDefault(); }}
                onDrop={(e) => { e.preventDefault(); void reorderHistory(h.id); }}>
                <div className="history-title">
                  <button className="icon-button history-drag" draggable
                    aria-label={`拖动排序 ${h.name || h.display_name}`} title="拖动调整历史顺序"
                    onDragStart={(e) => { setDragged(h.id); e.dataTransfer.setData('text/plain', h.id); e.dataTransfer.effectAllowed = 'move'; }}
                    onDragEnd={() => setDragged(null)}><GripVertical size={16} /></button>
                  <input
                    type="checkbox"
                    aria-label={`选择 ${h.name || h.display_name}`}
                    checked={selected.includes(h.id)}
                    onChange={(e) =>
                      setSelected(
                        e.target.checked
                          ? [...selected, h.id]
                          : selected.filter((id) => id !== h.id),
                      )
                    }
                  />
                  <div>
                    <button
                      className="text-button"
                      title="重命名实验"
                      onClick={() =>
                        action(async () => {
                          const name = prompt(
                            "实验名称",
                            h.name || h.display_name,
                          );
                          if (name)
                            await api(
                              `/api/history/${h.id}`,
                              { name },
                              "PATCH",
                            );
                        })
                      }
                    >
                      <h3>{h.name || h.display_name}</h3>
                    </button>
                    <small className="muted">
                      {h.source?.path || h.source_path || h.path || h.remote_path || "本地缓存"}
                    </small>
                  </div>
                  <span className={`status ${h.status}`}>
                    {statusNames[h.status] || h.status || "已导入"}
                  </span>
                  <span className="sync-label">
                    {h.sync_status || "已缓存"}
                  </span>
                </div>
                <div className="history-meta">
                  <button
                    className="tag"
                    onClick={() =>
                      action(async () => {
                        const tags = prompt(
                          "标签，用逗号分隔",
                          (h.tags || []).join(", "),
                        );
                        if (tags !== null)
                          await api(
                            `/api/history/${h.id}`,
                            {
                              tags: tags
                                .split(/[,，]/)
                                .map((x) => x.trim())
                                .filter(Boolean),
                            },
                            "PATCH",
                          );
                      })
                    }
                  >
                    {h.tags?.join(" · ") || "＋添加标签"}
                  </button>
                  <button
                    className="text-button muted"
                    onClick={() =>
                      action(async () => {
                        const notes = prompt("实验备注", h.notes || "");
                        if (notes !== null)
                          await api(`/api/history/${h.id}`, { notes }, "PATCH");
                      })
                    }
                  >
                    {h.notes || "添加实验备注"}
                  </button>
                </div>
                <div className="history-actions">
                  {h.run_id && <button onClick={() => onOpenRun(h.run_id)}>查看实验曲线</button>}
                  <button
                    disabled={!h.parameters}
                    onClick={() => onLoad({
                      training: h.parameters.training || h.parameters,
                      runtime: h.runtime || h.parameters.runtime,
                      project_id: h.project_id,
                      display_name: h.display_name || h.name,
                    })}
                  >
                    载入参数到编辑区
                  </button>
                  {h.source?.kind === 'remote' && !h.remote_deleted && <button onClick={() => action(async () => {
                    const value = await api(`/api/history/${h.id}/resume-editor`, {});
                    onLoad(value);
                  })}>载入续跑到编辑区</button>}
                  <a className="button" href={machinePath(`/api/history/${h.id}/export`)}>
                    <Download size={14} />
                    导出实验
                  </a>
                  <button
                    disabled={h.remote_deleted}
                    onClick={() =>
                      action(() => api("/api/history/import", {source:h.source,name:h.name}))
                    }
                  >
                    同步最终文件
                  </button>
                  <button
                    onClick={() =>
                      action(() =>
                        api(
                          `/api/history/${h.id}`,
                          { archived: h.visibility !== "archived" },
                          "PATCH",
                        ),
                      )
                    }
                  >
                    {h.visibility === "archived" ? "恢复显示" : "归档隐藏"}
                  </button>
                  <button
                    onClick={() =>
                      action(async () => {
                        if (
                          confirm("从历史列表移除？文件保留，以后可重新导入。")
                        )
                          await api(
                            `/api/history/${h.id}`,
                            undefined,
                            "DELETE",
                          );
                      })
                    }
                  >
                    从历史移除
                  </button>
                  <button
                    className="danger subtle"
                    title="删除实验文件"
                    aria-label={`删除 ${h.name || h.display_name} 的实验文件`}
                    onClick={() => setDeletion({ id: h.id, name: h.name || h.display_name,
                      source: h.source, remote_deleted: h.remote_deleted, status: h.status })}
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              </article>
            ))}
          </div>
        )}
      </section>
      {source && (
        <DirectoryPicker
          source={source}
          initial={source === "remote" ? settings.remote_import_root : settings.local_import_root}
          onSelect={(path) =>
            action(async () => {
              await api("/api/history/import", { source, path });
              setSource("");
              notify("实验已导入历史");
            })
          }
          close={() => setSource("")}
        />
      )}{" "}
      {deletion && (
        <Modal title={deletion.confirmation_token ? "永久删除文件" : "删除实验文件"} close={() => setDeletion(null)}>
          {!deletion.confirmation_token ? <>
            <p>选择要删除「{deletion.name}」的哪一处文件；下一步会列出目录并要求确认。</p>
            <div className="row">
              <button disabled={deletion.loading || ["running", "external_running", "stopping", "queued", "starting"].includes(deletion.status)}
                onClick={() => previewDeletion("local")}>本地缓存</button>
              {deletion.source?.kind === "remote" && !deletion.remote_deleted && <button
                disabled={deletion.loading || ["running", "external_running", "stopping", "queued", "starting"].includes(deletion.status)}
                onClick={() => previewDeletion("remote")}>云端目录</button>}
            </div>
            {deletion.source?.kind !== "remote" && <p className="muted">此实验从本地导入，没有云端目录；原始导入目录会保留。</p>}
            {deletion.remote_deleted && <p className="muted">云端目录已删除，当前仅保留缓存。</p>}
            {["running", "external_running", "stopping", "queued", "starting"].includes(deletion.status) && <p className="warning">运行或排队中的实验不能删除文件。</p>}
          </> : <>
            <p>将永久删除「{deletion.name}」的{deletion.scope === "remote" ? "云端目录，本地缓存会保留" : "本地缓存，原始实验目录会保留"}，无法撤销。</p>
            <pre>{(deletion.targets || []).map((x: any) => typeof x === "string" ? x : JSON.stringify(x)).join("\n")}</pre>
          </>}
          {deletion.loading && <p className="row" role="status"><span className="spinner" />{deletion.confirmation_token ? "正在删除…" : "正在读取待删除文件…"}</p>}
          {deletion.error && <p className="warning" role="alert">{deletion.error}</p>}
          <footer>
            <button onClick={() => setDeletion(null)}>取消</button>
            {deletion.confirmation_token && <button
              className="danger"
              disabled={deletion.loading}
              onClick={() => confirmDeletion()}
            >
              确认永久删除
            </button>}
          </footer>
        </Modal>
      )}
    </>
  );
}
