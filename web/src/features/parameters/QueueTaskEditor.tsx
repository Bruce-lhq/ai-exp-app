import { machineStorage } from "../../app/machine";
import { useEffect, useRef, useState } from 'react';
import { api, type Parameters } from '../../app/api';
import { ParameterPage } from './ParameterPage';
import { queueEditorOwner, type QueueDraft, type QueueEditRun } from './queueEdit';

export function QueueTaskEditor({ run, notify, done }: { run: QueueEditRun; notify: (s: string) => void; done: () => void }) {
  const key = `queue.editor.draft:${run.id}`;
  const [initial] = useState(() => {
    try {
      const cached = JSON.parse(machineStorage.getItem(key) || 'null');
      if (cached?.token === run.edit.token && cached.revision === run.edit.revision)
        return { ...run, edit: { ...run.edit, draft: cached.draft } };
      if (cached?.token === run.edit.token && JSON.stringify(cached.draft) !== JSON.stringify(run.edit.draft)) {
        machineStorage.setItem(`${key}.conflict`, JSON.stringify(cached));
        if (confirm('另一窗口已更新此任务的草稿。是否恢复本机未同步的修改？取消则使用云端草稿，本机副本仍会保留。'))
          return { ...run, edit: { ...run.edit, draft: cached.draft } };
      }
    } catch { /* A malformed cache cannot replace the cloud draft. */ }
    return run;
  });
  const [status, setStatus] = useState('草稿已同步；此任务在保存或取消前不会启动');
  const revision = useRef(run.edit.revision);
  const sequence = useRef<Promise<unknown>>(Promise.resolve());
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const latest = useRef<QueueDraft>(initial.edit.draft);
  const stopped = useRef(false);
  const draftKey = useRef(JSON.stringify(run.edit.draft));
  function cache(draft: QueueDraft) {
    machineStorage.setItem(key, JSON.stringify({ token: run.edit.token, revision: revision.current, draft }));
  }
  function send(path: string, draft: QueueDraft, method: string) {
    const request = sequence.current.catch(() => {}).then(async () => {
      const result = await api(path, { owner: queueEditorOwner(), token: run.edit.token, revision: revision.current, draft }, method, { background: method === 'PATCH' });
      if (method === 'PATCH') { revision.current = result.revision; cache(latest.current); }
      return result;
    });
    sequence.current = request;
    return request;
  }
  function changed(draft: QueueDraft) {
    if (stopped.current) return;
    latest.current = draft; cache(draft);
    clearTimeout(timer.current);
    if (JSON.stringify(draft) === draftKey.current) return;
    setStatus('草稿已保存在本机，正在同步…');
    timer.current = setTimeout(() => {
      void send(`/api/queue/${run.id}/edit`, draft, 'PATCH').then(() => {
        draftKey.current = JSON.stringify(draft);
        setStatus(JSON.stringify(latest.current) === draftKey.current ? '草稿已同步；此任务等待保存或取消' : '正在同步最新修改…');
      }).catch((error) => setStatus(`草稿保留在本机：${error.message}`));
    }, 800);
  }
  useEffect(() => () => { clearTimeout(timer.current); }, []);
  return <>
    <p className="warning" role="status">正在修改队列任务：{run.display_name}。位置保留，后续任务不会越过它。{status}</p>
    <ParameterPage notify={notify} queueEditing={initial}
      onQueueDraft={changed}
      onQueueSave={async (parameters: Parameters, name: string) => {
        clearTimeout(timer.current); stopped.current = true;
        try {
          await send(`/api/queue/${run.id}/edit/save`, { ...latest.current, parameters, display_name: name }, 'POST');
          machineStorage.removeItem(key); notify('队列任务已更新，按原顺序等待运行'); done();
        } catch (error) { stopped.current = false; throw error; }
      }}
      onQueueCancel={async () => {
        clearTimeout(timer.current); stopped.current = true;
        try {
          await sequence.current.catch(() => {});
          await api(`/api/queue/${run.id}/edit`, { owner: queueEditorOwner() }, 'DELETE');
          machineStorage.removeItem(key); notify('已取消修改，任务恢复原参数和原位置'); done();
        } catch (error) { stopped.current = false; throw error; }
      }} />
  </>;
}
