import { machineStorage } from "../../app/machine";
import { api, type Parameters } from '../../app/api';
export type RunDraft = { project_id: string; display_name: string; mode: string; parameters: Parameters;
  resume_ticket?: string; code: {kind: string; ref: string | null} };
export type Submission = { id: string; draft: RunDraft; state: 'pending' | 'submitting' | 'done' | 'failed';
  validated?: Parameters; warnings?: string[]; error?: string };
const key = 'experiment.submissions.v1';
function restore(): Submission[] {
  try {
    return JSON.parse(machineStorage.getItem(key) || '[]')
      .filter((v: Submission) => v && v.state !== 'done')
      .map((v: Submission) => ({...v, state: v.state === 'submitting' ? 'pending' : v.state}));
  }
  catch { return []; }
}
let tasks: Submission[] = restore(), running = false;
const listeners = new Set<() => void>();
export const submissionSnapshot = () => tasks;
export const subscribeSubmissions = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
function save(next: Submission[]) {
  machineStorage.setItem(key, JSON.stringify(next)); tasks = next; listeners.forEach(listener => listener());
}
function change(id: string, values: Partial<Submission>) { save(tasks.map(task => task.id === id ? {...task, ...values} : task)); }
export async function processSubmissions() {
  if (running) return;
  running = true;
  try {
    for (;;) {
      const task = tasks.find(v => v.state === 'pending'); if (!task) break;
      change(task.id, {state:'submitting',error:undefined});
      try {
        let parameters = task.validated;
        if (!parameters) {
          const result = await api(`/api/projects/${task.draft.project_id}/parameters/validate`, {
            parameters:task.draft.parameters, resume_ticket:task.draft.resume_ticket, code:task.draft.code,
          }, undefined, {background:true});
          if (result.errors?.length) throw Error(result.errors.map((e: any) => `${e.field}: ${e.message}`).join('；'));
          parameters = result.parameters;
          change(task.id, {validated:parameters,warnings:(result.warnings || []).map((w: any) => `${w.field ? w.field + ': ' : ''}${w.message || w}`)});
        }
        await api('/api/runs', {...task.draft,parameters,run_id:task.id,request_id:task.id}, undefined, {background:true});
        save(tasks.filter(item => item.id !== task.id));
      } catch (error) { change(task.id, {state:'failed',error:(error as Error).message}); }
    }
  } finally { running = false; }
}
export function submitExperiment(draft: RunDraft) {
  const captured = structuredClone(draft);
  const same = tasks.find(task => task.state !== 'done' && JSON.stringify(task.draft) === JSON.stringify(captured));
  if (same) { if (same.state === 'failed') retrySubmission(same.id); return same.id; }
  const id = crypto.randomUUID();
  save([...tasks,{id,draft:captured,state:'pending'}]); void processSubmissions(); return id;
}
export function retrySubmission(id: string) { change(id,{state:'pending',error:undefined}); void processSubmissions(); }
export function dismissSubmission(id: string) { save(tasks.filter(task => task.id !== id || !['done','failed'].includes(task.state))); }
