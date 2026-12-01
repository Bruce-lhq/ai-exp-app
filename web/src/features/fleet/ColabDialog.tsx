import { useCallback, useEffect, useState } from "react";
import { Check, Cloud, RefreshCw, X } from "lucide-react";
import { api } from "../../app/api";

type ColabSession = {
  name: string | null;
  endpoint: string;
  hardware: string;
  shape: string;
  variant: string;
};

type ColabMachine = {
  machine: string;
  session: string;
  accelerator: string;
  high_mem: boolean;
  origin: string;
  alive: boolean;
};

type ColabStatus = {
  binary: string | null;
  sessions: ColabSession[];
  usage: string;
  machines: ColabMachine[];
  error?: string;
};

type ColabCreateResult = {
  machine: string;
  session: string;
  accelerator: string;
  python: string;
  gpus: string[];
  origin: string;
};

export function ColabDialog({ onClose, onChanged }: { onClose: () => void; onChanged?: () => void }) {
  const [status, setStatus] = useState<ColabStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [session, setSession] = useState("");
  const [gpu, setGpu] = useState("T4");
  const [highMem, setHighMem] = useState(false);
  const [attach, setAttach] = useState(false);
  const [error, setError] = useState("");
  const [created, setCreated] = useState<ColabCreateResult | null>(null);

  const loadStatus = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api<ColabStatus>("/api/colab", undefined, "GET", { timeoutMs: 50000 });
      setStatus(res);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = session.trim();
    if (!trimmed) {
      setError("请输入 Colab 会话名称（小写字母、数字或短横线）");
      return;
    }
    setSubmitting(true);
    setError("");
    setCreated(null);
    try {
      const res = await api<ColabCreateResult>(
        "/api/colab/sessions",
        {
          session: trimmed,
          gpu: attach || gpu === "CPU" ? null : gpu,
          high_mem: attach ? false : highMem,
          attach,
        },
        "POST",
        { timeoutMs: 420000 },
      );
      setCreated(res);
      setSession("");
      window.dispatchEvent(new Event("machines-updated"));
      onChanged?.();
      await loadStatus();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="share-modal-backdrop" role="dialog" aria-modal="true" aria-label="Google Colab 运行时（实验性）">
      <div className="share-modal">
        <div className="share-modal-header">
          <div>
            <h2>Google Colab（实验性）</h2>
            <small>通过官方 `colab` CLI 临时拉起或接入远端运行时</small>
          </div>
          <div className="fleet-heading-actions">
            <button type="button" className="share-icon-btn" onClick={() => void loadStatus()} disabled={loading || submitting} aria-label="刷新 Colab 状态">
              <RefreshCw size={14} />
            </button>
            <button type="button" className="share-icon-btn" onClick={onClose} aria-label="关闭">
              <X size={16} />
            </button>
          </div>
        </div>

        {loading && <div className="share-muted">正在读取 Colab 会话与额度…</div>}
        {status?.error && <p className="share-error">{status.error}</p>}
        {error && <p className="share-error">{error}</p>}

        {status && (
          <>
            <div className="share-field">
              <label>远端活跃会话（{status.sessions.length}）</label>
              {status.sessions.length === 0 ? (
                <div className="share-muted">暂无远端 Colab 会话</div>
              ) : (
                <div className="colab-session-list">
                  {status.sessions.map((s) => (
                    <div className="colab-session-row" key={s.endpoint}>
                      <div>
                        <strong>{s.name || "?"}</strong> · {s.hardware} ({s.shape}) · {s.variant}
                      </div>
                      {s.name && (
                        <button
                          type="button"
                          className="fleet-action-btn"
                          onClick={() => {
                            setSession(s.name || "");
                            setAttach(true);
                          }}
                        >
                          填入接入
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>

            {status.usage && (
              <div className="share-field">
                <label>计算单元额度</label>
                <pre className="colab-usage-pre">{status.usage}</pre>
              </div>
            )}
          </>
        )}

        <form onSubmit={handleSubmit} className="share-field">
          <div className="colab-form-grid">
            <div className="share-field">
              <label htmlFor="colab-session-input">会话名称</label>
              <input
                id="colab-session-input"
                type="text"
                value={session}
                onChange={(e) => setSession(e.target.value)}
                placeholder="例如 smoke-t4"
                disabled={submitting}
              />
            </div>
            <div className="share-field">
              <label htmlFor="colab-gpu-select">加速器</label>
              <select
                id="colab-gpu-select"
                value={gpu}
                onChange={(e) => setGpu(e.target.value)}
                disabled={submitting || attach}
              >
                <option value="CPU">CPU</option>
                <option value="T4">T4</option>
                <option value="L4">L4</option>
                <option value="G4">G4</option>
                <option value="A100">A100</option>
                <option value="H100">H100</option>
              </select>
            </div>
          </div>

          <label className="share-env-toggle">
            <input type="checkbox" checked={highMem} onChange={(e) => setHighMem(e.target.checked)} disabled={submitting || attach} />
            <span>高内存规格（--high-mem）</span>
          </label>
          <label className="share-env-toggle">
            <input type="checkbox" checked={attach} onChange={(e) => setAttach(e.target.checked)} disabled={submitting} />
            <span>接入已有运行时（attach，不新建 VM）</span>
          </label>

          {created && (
            <p className="share-success">
              <Check size={15} />
              已接入 {created.machine}（{created.accelerator} · Python {created.python}）
            </p>
          )}

          <div className="share-modal-footer">
            <button type="button" onClick={onClose} disabled={submitting}>
              关闭
            </button>
            <button type="submit" className="primary" disabled={submitting}>
              <Cloud size={15} />
              {submitting ? "正在分配并部署代理（可能需要数分钟）…" : attach ? "接入已有会话" : "创建并接入运行时"}
            </button>
          </div>
        </form>

        <div className="share-warn">
          实验性功能：通过 SSH 接入 Colab 需付费方案或计算单元余额（Colab 服务条款限制）；临时运行时释放后远端文件将全部丢失，使用完毕请及时释放以避免持续计费。
        </div>
      </div>
    </div>
  );
}
