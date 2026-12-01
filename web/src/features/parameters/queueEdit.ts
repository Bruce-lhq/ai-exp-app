import { machineStorage } from "../../app/machine";
import type { Field, Parameters, Run } from '../../app/api';
import type { ParameterPreview } from './preview';
export type QueueDraft = { display_name: string; parameters: Parameters; inputs?: Record<string, string> };
export type QueueEditRun = Run & {
  project_id: string; project_name: string; snapshot: { id: string; path: string };
  schema: { fields: Field[]; preview?: ParameterPreview; integration?: any };
  code?: { ref?: string }; resume_path?: string;
  edit: { owner: string; token: string; revision: number; draft: QueueDraft };
};
export function queueEditorOwner() {
  const key = 'queue.editor.owner';
  let owner = machineStorage.getItem(key);
  if (!owner) { owner = crypto.randomUUID(); machineStorage.setItem(key, owner); }
  return owner;
}
