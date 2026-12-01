import {useEffect, useState} from 'react';
import {RefreshCw} from 'lucide-react';
import {api} from '../../app/api';

export function formatStorage(bytes: number | undefined) {
  if (bytes === undefined || !Number.isFinite(bytes) || bytes < 0) return '—';
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  const index = Math.min(units.length - 1, Math.floor(Math.log10(Math.max(1, bytes)) / 3));
  return `${Number((bytes / 1000 ** index).toFixed(2))} ${units[index]}`;
}

export function StorageSummary() {
  const [value, setValue] = useState<any>({loading:true});
  async function refresh(force = false) {
    try {
      const next = await api(`/api/history/storage${force ? '?refresh=true' : ''}`);
      setValue(next);
    } catch (error) {
      setValue((current: any) => ({...current, loading:false, error:(error as Error).message}));
    }
  }
  useEffect(() => { void refresh(); }, []);
  useEffect(() => {
    const timer = setInterval(() => void refresh(), value.loading ? 2000 : 60000);
    return () => clearInterval(timer);
  }, [value.loading]);
  return <section className="history-storage" aria-label="云端空间占用"
    title={`${value.path || '尚未配置云端实验目录'}${value.updated_at ? ` · 更新于 ${new Date(value.updated_at * 1000).toLocaleTimeString()}` : ''}${value.error ? ` · ${value.error}` : ''}`}>
    <span>云端占用 <strong>{formatStorage(value.used_bytes)}</strong></span>
    <span>文件系统可用 <strong>{formatStorage(value.filesystem_available_bytes)}</strong></span>
    <button className="icon-button" disabled={value.loading} onClick={() => void refresh(true)}
      aria-label={value.loading ? '统计中…' : '刷新空间'}>
      {value.loading ? <span className="spinner" /> : <RefreshCw size={14} />}
    </button>
    {value.error && <small className="warning" role="alert">统计暂不可用</small>}
  </section>;
}
