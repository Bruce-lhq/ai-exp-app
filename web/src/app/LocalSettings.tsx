import { useEffect, useState } from "react";
import { Plus, Server, Trash2 } from "lucide-react";
import { api } from "./api";
import { getActiveMachine, setActiveMachine } from "./machine";
import { useWorkbenchMode, type WorkbenchMode } from "./mode";
import { Modal } from "./ui";

export type LocalSettings = Record<string, string>;
export type SettingsResponse = { local_settings: LocalSettings; configured: boolean };

type MachineProfileItem = {
  name: string;
  label?: string;
  note?: string;
  port?: number;
  is_primary?: boolean;
  configured?: boolean;
  local_settings?: LocalSettings;
};

type MachineInventory = {
  current: string;
  primary?: string;
  names: string[];
  items?: MachineProfileItem[];
};

const fields = [
  ["ssh_alias", "SSH 主机别名"],
  ["remote_root", "云端工作台目录"],
  ["remote_projects_root", "云端代码目录"],
  ["remote_runs_root", "云端实验目录"],
  ["remote_data_root", "云端数据目录"],
  ["local_import_root", "本地实验导入目录"],
] as const;

const advancedFields = [
  ["remote_agent", "云端代理路径"],
  ["remote_python", "云端 Python"],
  ["remote_state_dir", "云端状态目录"],
  ["remote_groups_root", "云端实验组目录"],
  ["remote_tasks_root", "云端一次性任务目录"],
  ["remote_import_root", "云端导入起始目录"],
] as const;

const requiredFields = new Set(["ssh_alias", "remote_agent", "remote_python", "remote_runs_root"]);
const ALL_PAGES = [
  ["home", "首页"],
  ["matrix", "Matrix"],
  ["configure", "配置实验"],
  ["monitor", "运行监控"],
  ["history", "历史管理"],
  ["analysis", "画图与列表"],
] as const;

const EMPTY_NEW_SERVER: LocalSettings = {
  connection_mode: "ssh",
  ssh_alias: "",
  remote_root: "",
  remote_projects_root: "",
  remote_runs_root: "",
  remote_data_root: "",
  local_import_root: "~/gpu_downloads/",
  remote_agent: "",
  remote_python: "python3",
  remote_state_dir: "",
  remote_groups_root: "",
  remote_tasks_root: "",
  remote_import_root: "/",
};

export function LocalSettingsDialog({
  initial,
  firstRun,
  close,
  notify,
}: {
  initial: LocalSettings;
  firstRun: boolean;
  close: () => void;
  notify: (message: string) => void;
}) {
  const { modes, currentId, saveModes } = useWorkbenchMode();
  const [draft, setDraft] = useState<LocalSettings>(initial || {});
  const [inventory, setInventory] = useState<MachineInventory | null>(null);
  const [selectedServer, setSelectedServer] = useState<string>("");
  const [creatingNew, setCreatingNew] = useState(false);
  const [newServerName, setNewServerName] = useState("");
  const [serverLabel, setServerLabel] = useState("");
  const [serverNote, setServerNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [modeDrafts, setModeDrafts] = useState<WorkbenchMode[]>(modes);
  const [newModeId, setNewModeId] = useState("");
  const [newModeLabel, setNewModeLabel] = useState("");
  const [newModeFocus, setNewModeFocus] = useState<"curve" | "timeline">("timeline");
  const [healCfg, setHealCfg] = useState({
    enabled: false,
    command: "claude -p --output-format text",
    max_retries: 2,
    allow_code_fix: true,
    suppress_failure_notifications: true,
  });

  useEffect(() => {
    setModeDrafts(modes);
  }, [modes]);

  useEffect(() => {
    if (firstRun) return;
    api<typeof healCfg>("/api/auto-heal/config", undefined, "GET", { background: true })
      .then((res) => {
        if (res && typeof res.command === "string") setHealCfg(res);
      })
      .catch(() => {});
  }, [firstRun]);

  useEffect(() => {
    let alive = true;
    api<MachineInventory>("/api/machines", undefined, "GET", { background: true })
      .then((res) => {
        if (!alive || !res || !Array.isArray(res.items) || !res.items.length) return;
        setInventory(res);
        const active = getActiveMachine() || res.primary || res.current || res.items[0].name;
        const found = res.items.find((item) => item.name === active) || res.items[0];
        setSelectedServer(found.name);
        setServerLabel(found.label && found.label !== found.name ? found.label : "");
        setServerNote(found.note || "");
        if (found.local_settings && Object.keys(found.local_settings).length > 0) {
          setDraft(found.local_settings);
        }
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

  function selectExistingServer(item: MachineProfileItem) {
    setCreatingNew(false);
    setError("");
    setSelectedServer(item.name);
    setServerLabel(item.label && item.label !== item.name ? item.label : "");
    setServerNote(item.note || "");
    if (item.local_settings) setDraft(item.local_settings);
  }

  function startNewServer() {
    setCreatingNew(true);
    setError("");
    setNewServerName("");
    setServerLabel("");
    setServerNote("");
    setDraft({ ...EMPTY_NEW_SERVER });
  }

  const localMode = draft.connection_mode === "local";
  const registeredNames = inventory?.names || [];
  const selectedItem = inventory?.items?.find((item) => item.name === selectedServer);
  const canRemoveSelected = !creatingNew && registeredNames.length > 1 && selectedItem && !selectedItem.is_primary;

  const input = ([key, originalTitle]: readonly [string, string]) => {
    const title = localMode && key === "ssh_alias" ? "代理主机标识" : originalTitle;
    return (
      <label key={key} className="local-setting-field">
        {title}
        {(requiredFields.has(key) || (localMode && key === "remote_state_dir")) && " *"}
        <input
          aria-label={title}
          value={draft[key] || ""}
          onChange={(event) => {
            const value = event.target.value;
            const next = { ...draft, [key]: value };
            if (creatingNew && key === "remote_root" && value.trim().startsWith("/")) {
              const root = value.trim().replace(/\/+$/, "");
              if (!draft.remote_agent) next.remote_agent = `${root}/.ai-exp/agent.pyz`;
              if (!draft.remote_runs_root) next.remote_runs_root = `${root}/runs`;
              if (!draft.remote_projects_root) next.remote_projects_root = `${root}/projects`;
            }
            setDraft(next);
          }}
        />
      </label>
    );
  };

  async function removeCurrentServer() {
    if (!selectedServer || !canRemoveSelected) return;
    if (!window.confirm(`从工作台移除服务器 ${selectedServer}？本地已缓存的历史与下载文件仍会保留在磁盘上。`)) return;
    setSaving(true);
    setError("");
    try {
      await api(`/api/machines/${encodeURIComponent(selectedServer)}`, {}, "DELETE");
      if (getActiveMachine() === selectedServer) {
        setActiveMachine("", inventory?.primary || "");
      }
      window.dispatchEvent(new Event("machines-updated"));
      notify(`已移除服务器 ${selectedServer}（本地缓存文件保留）`);
      close();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal title={firstRun ? "设置工作空间" : "工作空间设置"} close={close}>
      {!firstRun && (
        <div className="server-manager-bar" role="region" aria-label="GPU 服务器管理">
          <div className="server-manager-tabs">
            {(inventory?.items || []).map((item) => (
              <button
                type="button"
                key={item.name}
                className={!creatingNew && selectedServer === item.name ? "primary" : ""}
                onClick={() => selectExistingServer(item)}
              >
                <Server size={14} />
                {item.name}
                {item.is_primary && <small>主</small>}
              </button>
            ))}
            <button type="button" className={creatingNew ? "primary" : ""} onClick={startNewServer}>
              <Plus size={14} />
              新增 GPU 服务器
            </button>
          </div>
        </div>
      )}

      <p>
        {creatingNew
          ? "新增一台独立的 GPU 服务器工作空间：保存后自动分配本地端口与隔离缓存，无需修改任何代码或上传私密配置。"
          : localMode
            ? "工作台直接使用所在 GPU 的实验代理与现有队列，不再 SSH 登录自己。代理主机标识须与现有配置一致。"
            : "填写后台所在电脑使用的 SSH 主机和目录。设置保存在本地忽略的私有目录，不会随 Git 提交。"}
      </p>
      <p>“本地”目录指工作台后台所在电脑的目录。部署在 GPU 时，本地导入也浏览 GPU 文件，不是 iPhone 文件夹。</p>
      <p>
        * 为运行实验所需；实验目录请填写绝对路径；数据目录仅在训练项目需要时填写。
        {localMode && "本机模式的 Python、代理和状态目录均须为绝对路径，状态目录必须复用现有代理目录。"}
      </p>

      <form
        onSubmit={async (event) => {
          event.preventDefault();
          setSaving(true);
          setError("");
          try {
            const trimmed = Object.fromEntries(
              Object.entries(draft).map(([key, value]) => [key, typeof value === "string" ? value.trim() : value]),
            );
            if (creatingNew) {
              const targetName = newServerName.trim();
              if (!targetName) throw new Error("请填写新服务器标识（例如 h200 或 a100-4）");
              if (!trimmed.remote_agent) {
                trimmed.remote_agent = trimmed.remote_root
                  ? `${trimmed.remote_root.replace(/\/+$/, "")}/agent.pyz`
                  : ".local/share/ai-exp-app/agent.pyz";
              }
              await api(`/api/machines/${encodeURIComponent(targetName)}`, {
                create_only: true,
                label: serverLabel.trim(),
                note: serverNote.trim(),
                local_settings: { ...trimmed, ssh_alias: trimmed.ssh_alias || targetName },
              }, "PUT");
              window.dispatchEvent(new Event("machines-updated"));
              setActiveMachine(targetName, inventory?.primary || "");
              notify(`已添加并切换到 GPU 服务器 ${targetName}`);
              close();
              return;
            }

            if (registeredNames.length > 0 && selectedServer) {
              await api(`/api/machines/${encodeURIComponent(selectedServer)}`, {
                label: serverLabel.trim(),
                note: serverNote.trim(),
                local_settings: trimmed,
              }, "PUT");
              window.dispatchEvent(new Event("machines-updated"));
              notify(`服务器 ${selectedServer} 设置已保存`);
              close();
              return;
            }

            await api<SettingsResponse>("/api/settings/local", trimmed, "PUT");
            notify("工作空间设置已保存");
            close();
          } catch (failure) {
            setError((failure as Error).message);
          } finally {
            setSaving(false);
          }
        }}
      >
        {creatingNew && (
          <div className="local-settings-fields">
            <label className="local-setting-field">
              服务器标识 *
              <input
                aria-label="服务器标识"
                placeholder="例如 h200 或 a100-4"
                value={newServerName}
                onChange={(e) => {
                  const val = e.target.value;
                  setNewServerName(val);
                  if (!draft.ssh_alias || draft.ssh_alias === newServerName) {
                    setDraft({ ...draft, ssh_alias: val.trim() });
                  }
                }}
              />
            </label>
            <label className="local-setting-field">
              显示名称（可选）
              <input
                aria-label="显示名称"
                placeholder="例如 8×H200 节点"
                value={serverLabel}
                onChange={(e) => setServerLabel(e.target.value)}
              />
            </label>
          </div>
        )}

        <div className="local-settings-fields">
          <label className="local-setting-field">
            连接方式
            <select
              aria-label="连接方式"
              value={draft.connection_mode || "ssh"}
              onChange={(event) => setDraft({ ...draft, connection_mode: event.target.value })}
            >
              <option value="ssh">SSH 远端</option>
              <option value="local">本机 GPU 代理</option>
            </select>
          </label>
          {fields.map(input)}
          {(creatingNew || registeredNames.length > 0) && (
            <label className="local-setting-field">
              硬件与目录备注（可选）
              <input
                aria-label="硬件与目录备注"
                placeholder="例如 仅限写入 /nvme/user，禁止写 home"
                value={serverNote}
                onChange={(e) => setServerNote(e.target.value)}
              />
            </label>
          )}
        </div>

        <details className="local-settings-advanced">
          <summary>高级设置</summary>
          <div className="local-settings-fields">{advancedFields.map(input)}</div>
        </details>

        {!firstRun && (
          <details className="local-settings-advanced">
            <summary>实验范式模式管理（预训练 / 后训练 / 新实验类型）</summary>
            <div className="mode-editor-section">
              <p className="muted">
                不同实验阶段关注不同的侧栏入口与监控重心。可随时切换或新增自定义实验模式（保存在私有工作区）。
              </p>
              {modeDrafts.map((m, idx) => (
                <div key={m.id} className="mode-editor-row">
                  <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
                    <strong>
                      {m.label} <small className="muted">({m.id})</small>
                    </strong>
                    <label style={{ flexDirection: "row", alignItems: "center", gap: 6 }}>
                      监控默认视图
                      <select
                        aria-label={`${m.label} 监控默认视图`}
                        value={m.monitor_focus}
                        onChange={(e) => {
                          const next = [...modeDrafts];
                          next[idx] = { ...m, monitor_focus: e.target.value as "curve" | "timeline" };
                          setModeDrafts(next);
                        }}
                      >
                        <option value="curve">连续曲线优先 (PPL / Loss)</option>
                        <option value="timeline">阶段评测与队列优先</option>
                      </select>
                    </label>
                  </div>
                  <div className="row" style={{ flexWrap: "wrap", marginTop: 6 }}>
                    {ALL_PAGES.map(([pageId, pageName]) => (
                      <label key={pageId} className="check" style={{ flexDirection: "row", alignItems: "center" }}>
                        <input
                          type="checkbox"
                          disabled={pageId === "home" || pageId === "monitor"}
                          checked={m.pages.includes(pageId)}
                          onChange={(e) => {
                            const pages = e.target.checked
                              ? [...m.pages, pageId]
                              : m.pages.filter((p) => p !== pageId);
                            const next = [...modeDrafts];
                            next[idx] = { ...m, pages };
                            setModeDrafts(next);
                          }}
                        />
                        {pageName}
                      </label>
                    ))}
                  </div>
                </div>
              ))}
              <div className="row" style={{ flexWrap: "wrap", marginTop: 8 }}>
                <input
                  aria-label="新模式标识"
                  placeholder="新模式 ID (如 rlhf)"
                  value={newModeId}
                  onChange={(e) => setNewModeId(e.target.value)}
                />
                <input
                  aria-label="新模式名称"
                  placeholder="显示名称 (如 强化微调)"
                  value={newModeLabel}
                  onChange={(e) => setNewModeLabel(e.target.value)}
                />
                <select
                  aria-label="新模式监控重心"
                  value={newModeFocus}
                  onChange={(e) => setNewModeFocus(e.target.value as "curve" | "timeline")}
                >
                  <option value="timeline">阶段评测与队列优先</option>
                  <option value="curve">连续曲线优先</option>
                </select>
                <button
                  type="button"
                  onClick={async () => {
                    const id = newModeId.trim();
                    const label = newModeLabel.trim();
                    if (!id || !label) return setError("请填写新模式 ID 与显示名称");
                    const updated: WorkbenchMode[] = [
                      ...modeDrafts,
                      {
                        id,
                        label,
                        pages: newModeFocus === "timeline"
                          ? ["home", "matrix", "configure", "monitor", "history", "analysis"]
                          : ["home", "configure", "monitor", "history", "analysis"],
                        monitor_focus: newModeFocus,
                      },
                    ];
                    try {
                      await saveModes({ current: id, modes: updated });
                      setNewModeId("");
                      setNewModeLabel("");
                      notify(`已新增并切换到「${label}」模式`);
                    } catch (err) {
                      setError((err as Error).message);
                    }
                  }}
                >
                  <Plus size={14} />
                  添加实验模式
                </button>
                <button
                  type="button"
                  onClick={async () => {
                    try {
                      await saveModes({ current: currentId, modes: modeDrafts });
                      notify("实验模式布局已更新");
                    } catch (err) {
                      setError((err as Error).message);
                    }
                  }}
                >
                  保存模式布局
                </button>
              </div>
            </div>
          </details>
        )}

        {!firstRun && (
          <details className="local-settings-advanced">
            <summary>AI 失败自动修复（两阶段分级自愈 · 支持本机 / 远程 Mac Mini）</summary>
            <div className="mode-editor-section">
              <p className="muted">
                实验失败时先由 AI 只读 Triage 诊断，再自动路由到保守运维（OOM 调 micro-batch / 换卡重挂）或高自治代码修复；仅在超出重试上限或需人工决策时发桌面通知。配置保存在私有 auto-heal.json，不随 Git 提交。
              </p>
              <label className="check" style={{ flexDirection: "row", alignItems: "center" }}>
                <input
                  type="checkbox"
                  checked={healCfg.enabled}
                  onChange={(e) => setHealCfg({ ...healCfg, enabled: e.target.checked })}
                />
                启用失败自动修复（开启后仅接管新失败实验，并静默原失败提醒）
              </label>
              <label className="local-setting-field">
                无头 CLI Agent 命令模板（本机实测可用 claude -p / codex exec；远程 Mac Mini 改为 ssh macmini "claude -p ..."）
                <input
                  aria-label="AI 自愈命令模板"
                  value={healCfg.command}
                  onChange={(e) => setHealCfg({ ...healCfg, command: e.target.value })}
                />
              </label>
              <div className="row" style={{ flexWrap: "wrap" }}>
                <label className="local-setting-field" style={{ maxWidth: 180 }}>
                  单实验最大自动重试次数
                  <input
                    aria-label="单实验最大自动重试次数"
                    type="number"
                    min={0}
                    max={10}
                    value={healCfg.max_retries}
                    onChange={(e) => setHealCfg({ ...healCfg, max_retries: Number(e.target.value) || 0 })}
                  />
                </label>
                <label className="check" style={{ flexDirection: "row", alignItems: "center", marginTop: 14 }}>
                  <input
                    type="checkbox"
                    checked={healCfg.allow_code_fix}
                    onChange={(e) => setHealCfg({ ...healCfg, allow_code_fix: e.target.checked })}
                  />
                  允许高自治代码修复通道（严禁改学习率/评测口径）
                </label>
              </div>
              <div>
                <button
                  type="button"
                  onClick={async () => {
                    try {
                      const saved = await api<typeof healCfg>("/api/auto-heal/config", healCfg, "PUT");
                      if (saved) setHealCfg(saved);
                      notify(healCfg.enabled ? "已开启 AI 失败自动修复" : "AI 自愈配置已保存");
                    } catch (err) {
                      setError((err as Error).message);
                    }
                  }}
                >
                  保存 AI 自愈设置
                </button>
              </div>
            </div>
          </details>
        )}

        {error && (
          <div role="alert" className="warning">
            {error}
          </div>
        )}
        <footer>
          {canRemoveSelected && (
            <button
              type="button"
              className="danger"
              style={{ marginRight: "auto" }}
              disabled={saving}
              onClick={() => void removeCurrentServer()}
            >
              <Trash2 size={14} />
              移除此服务器
            </button>
          )}
          <button type="button" onClick={close}>
            {firstRun ? "稍后设置，使用本地数据" : "取消"}
          </button>
          <button type="submit" className="primary" disabled={saving}>
            {saving ? "保存中…" : creatingNew ? "创建服务器" : "保存设置"}
          </button>
        </footer>
      </form>
    </Modal>
  );
}
