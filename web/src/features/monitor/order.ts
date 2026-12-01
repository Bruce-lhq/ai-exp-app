import type { Run } from "../../app/api";

type DatedRun = Run & {
  attempt_started_at?: number | string;
  started_at?: number | string;
  created_at?: number | string;
  attempts?: { started_at?: number | string }[];
};
const running = new Set(["running", "starting", "stopping", "external_running"]);
function timestamp(value: number | string | undefined): number {
  if (typeof value === "number") return Number.isFinite(value) ? value : 0;
  const parsed = value ? Date.parse(value) / 1000 : 0;
  return Number.isFinite(parsed) ? parsed : 0;
}
export function orderMonitorRuns(runs: DatedRun[], queue: Run[]): Run[] {
  const queued = new Map(queue.map((run, i) => [run.id, i]));
  const group = (run: Run) => running.has(run.status) ? 0
    : ["queued", "accepted"].includes(run.status) ? 1 : 2;
  const start = (run: DatedRun) => timestamp(run.attempt_started_at)
    || timestamp(run.attempts?.at(-1)?.started_at) || timestamp(run.started_at)
    || timestamp(run.created_at);
  return runs.map((run, index) => ({ run, index })).sort((a, b) => {
    const g = group(a.run), other = group(b.run);
    if (g !== other) return g - other;
    if (g === 1) return (queued.get(a.run.id) ?? Infinity) - (queued.get(b.run.id) ?? Infinity)
      || b.index - a.index;
    return (g === 0 ? start(b.run) - start(a.run)
      : timestamp(b.run.created_at) - timestamp(a.run.created_at)) || b.index - a.index;
  }).map(({ run }) => run);
}
