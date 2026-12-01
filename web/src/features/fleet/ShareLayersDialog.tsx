import { useCallback, useEffect, useState } from "react";
import { Check, FolderOpen, Package, X } from "lucide-react";
import { api } from "../../app/api";

type WorkspaceHint = { name: string; path: string; source?: string };
type LayerInfo = {
  layer: string;
  path: string;
  has_manifest: boolean;
  files: number;
  size_bytes: number;
};
type InspectResult = {
  ok: boolean;
  root: string;
  project_name: string;
  default_output: string;
  layers: Record<string, LayerInfo>;
  errors: string[];
  warnings: string[];
};
type ExportResult = {
  ok: boolean;
  output: string;
  layers: string[];
  files: number;
  zip_bytes: number;
};

const LAYER_LABELS: Record<string, { title: string; desc: string }> = {
  code: { title: "code · 实验代码", desc: "训练/评测引擎、算法与测试（零路径硬编码）" },
  task: { title: "task · 任务协议", desc: "Benchmark 规则、划分策略与评分器锁" },
  method: { title: "method · 方法配置", desc: "模型结构、规模与各基线超参定义" },
  plan: { title: "plan · 实验计划", desc: "学习率网格、seed 与对比矩阵配方" },
  workbench: { title: "workbench · 工作台适配", desc: "workbench.project.json 与 Matrix 接入脚本" },
  assets: { title: "assets · 大资源实体", desc: "数据集与底座权重（通常体量较大）" },
  artifacts: { title: "artifacts · 实验产物", desc: "结果汇总、分析报告与论文证据" },
};

const ORDER = ["code", "task", "method", "plan", "workbench", "artifacts", "assets"];

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

export function ShareLayersDialog({ onClose }: { onClose: () => void }) {
  const [workspaces, setWorkspaces] = useState<WorkspaceHint[]>([]);
  const [path, setPath] = useState("");
  const [inspect, setInspect] = useState<InspectResult | null>(null);
  const [selected, setSelected] = useState<string[]>(["code", "task", "method"]);
  const [includeEnvTemplate, setIncludeEnvTemplate] = useState(true);
  const [outputPath, setOutputPath] = useState("");
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState("");
  const [exported, setExported] = useState<ExportResult | null>(null);

  const inspectPath = useCallback(async (targetPath: string) => {
    const trimmed = targetPath.trim();
    if (!trimmed) return;
    setLoading(true);
    setError("");
    setExported(null);
    try {
      const res = await api<InspectResult>("/api/layers/inspect", { path: trimmed }, "POST");
      setInspect(res);
      const available = ORDER.filter((k) => Boolean(res.layers?.[k]));
      const auditDefaults = ["code", "task", "method"].filter((k) => available.includes(k));
      setSelected(auditDefaults.length ? auditDefaults : available);
      setOutputPath((prev) => prev || res.default_output || "");
    } catch (e) {
      setInspect(null);
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    api<{ workspaces: WorkspaceHint[] }>("/api/layers/workspaces", undefined, "GET")
      .then((res) => {
        const list = res.workspaces || [];
        setWorkspaces(list);
        if (list.length) {
          setPath(list[0].path);
          void inspectPath(list[0].path);
        }
      })
      .catch(() => {});
  }, [inspectPath]);

  const availableLayers = inspect ? ORDER.filter((k) => Boolean(inspect.layers?.[k])) : [];

  const toggleLayer = (kind: string) => {
    setSelected((prev) => (prev.includes(kind) ? prev.filter((item) => item !== kind) : [...prev, kind]));
  };

  const applyPreset = (kinds: string[]) => {
    setSelected(kinds.filter((k) => availableLayers.includes(k)));
  };

  const handleExport = async () => {
    if (!inspect || !selected.length || !outputPath.trim()) return;
    setExporting(true);
    setError("");
    setExported(null);
    try {
      const res = await api<ExportResult>(
        "/api/layers/export",
        {
          path: inspect.root,
          layers: selected,
          output: outputPath.trim(),
          include_env_template: includeEnvTemplate,
          project_name: inspect.project_name,
        },
        "POST",
      );
      setExported(res);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setExporting(false);
    }
  };

  return (
    <div className="share-modal-backdrop" role="dialog" aria-modal="true" aria-label="按层打包分享">
      <div className="share-modal">
        <header className="share-modal-header">
          <div>
            <h2>按层打包分享</h2>
            <small>自动排除 .env/、个人状态与缓存，仅导出勾选分层</small>
          </div>
          <button type="button" className="share-icon-btn" onClick={onClose} aria-label="关闭">
            <X size={16} />
          </button>
        </header>

        <div className="share-field">
          <label>目标实验项目目录</label>
          <div className="share-row">
            <input
              value={path}
              onChange={(e) => setPath(e.target.value)}
              placeholder="输入项目路径，例如 ~/.../posttrain-v2"
            />
            <button type="button" onClick={() => inspectPath(path)} disabled={loading || !path.trim()}>
              <FolderOpen size={14} />
              {loading ? "读取中…" : "读取"}
            </button>
          </div>
          {workspaces.length > 0 && (
            <div className="share-chips">
              {workspaces.slice(0, 6).map((w) => (
                <button
                  key={w.path}
                  type="button"
                  className={w.path === path ? "share-chip active" : "share-chip"}
                  onClick={() => {
                    setPath(w.path);
                    setOutputPath("");
                    void inspectPath(w.path);
                  }}
                >
                  {w.name}
                </button>
              ))}
            </div>
          )}
        </div>

        {inspect && (
          <>
            <div className="share-field">
              <div className="share-row-between">
                <label>选择要分享的分层</label>
                <div className="share-chips">
                  <button type="button" className="share-chip" onClick={() => applyPreset(["code", "task", "method"])}>
                    导师审查 (code+task+method)
                  </button>
                  <button
                    type="button"
                    className="share-chip"
                    onClick={() => applyPreset(["code", "task", "method", "plan"])}
                  >
                    含计划 (+plan)
                  </button>
                  <button type="button" className="share-chip" onClick={() => applyPreset(availableLayers)}>
                    全选
                  </button>
                </div>
              </div>
              {availableLayers.length === 0 ? (
                <p className="share-muted">该目录下未检测到标准分层子目录（code / task / method / plan / workbench）。</p>
              ) : (
                <div className="share-layer-list">
                  {availableLayers.map((kind) => {
                    const info = inspect.layers[kind];
                    const meta = LAYER_LABELS[kind] || { title: kind, desc: "" };
                    const checked = selected.includes(kind);
                    return (
                      <label key={kind} className={checked ? "share-layer-item checked" : "share-layer-item"}>
                        <input type="checkbox" checked={checked} onChange={() => toggleLayer(kind)} />
                        <div>
                          <strong>{meta.title}</strong>
                          <small>{meta.desc}</small>
                        </div>
                        <span className="share-layer-size">
                          {info.files} 文件 · {formatBytes(info.size_bytes)}
                        </span>
                      </label>
                    );
                  })}
                </div>
              )}
              <label className="share-env-toggle">
                <input
                  type="checkbox"
                  checked={includeEnvTemplate}
                  onChange={(e) => setIncludeEnvTemplate(e.target.checked)}
                />
                <span>附带脱敏的 .env.example.json 路径模板（方便对方绑定自己的数据/权重）</span>
              </label>
            </div>

            {inspect.errors.length > 0 && (
              <div className="share-warn">
                <strong>防泄露校验提示：</strong>
                <ul>
                  {inspect.errors.slice(0, 4).map((err, idx) => (
                    <li key={idx}>{err}</li>
                  ))}
                </ul>
              </div>
            )}

            <div className="share-field">
              <label>保存 ZIP 路径</label>
              <input
                value={outputPath}
                onChange={(e) => setOutputPath(e.target.value)}
                placeholder="/Users/.../Downloads/project-share.zip"
              />
            </div>
          </>
        )}

        {error && <p className="share-error" role="alert">{error}</p>}
        {exported && (
          <p className="share-success" role="status">
            <Check size={15} /> 已打包 {exported.files} 个文件（{formatBytes(exported.zip_bytes)}）→ {exported.output}
          </p>
        )}

        <footer className="share-modal-footer">
          <button type="button" onClick={onClose}>
            关闭
          </button>
          <button
            type="button"
            className="primary"
            onClick={handleExport}
            disabled={exporting || !inspect || !selected.length || !outputPath.trim()}
          >
            <Package size={15} />
            {exporting ? "打包中…" : "打包保存 ZIP"}
          </button>
        </footer>
      </div>
    </div>
  );
}
