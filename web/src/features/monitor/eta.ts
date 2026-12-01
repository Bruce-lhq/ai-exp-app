export type ProgressPoint = { tokens: number; elapsed_s: number };
export type ProgressEstimate = {
  eta_seconds: number | null;
  observed_at: number;
  scope?: "run" | "phase";
  source?: "protocol" | "metrics" | "log" | "history";
  finished?: boolean;
  overrun?: boolean;
  calibrated?: boolean;
  sample_count?: number;
};
export type ProgressTiming = {
  estimate?: ProgressEstimate | null;
  sequence?: { finish_at: number | null; finished: boolean };
  bar?: { observed_at: number; seconds: number | null };
  target_tokens?: number;
  first_train?: ProgressPoint | null;
  first_eval?: ProgressPoint | null;
  latest?: ProgressPoint | null;
  stage?: { completed: number; total: number; last_at: number | null; seconds_per_stage: number | null; longest_stage?: number | null };
};

type TimedRun = { status: string; progress_timing?: ProgressTiming | null };
const active = new Set(["starting", "running", "stopping", "external_running"]);
const valid = (point: ProgressPoint | null | undefined): point is ProgressPoint =>
  !!point && Number.isFinite(point.tokens) && point.tokens >= 0 &&
  Number.isFinite(point.elapsed_s) && point.elapsed_s >= 0;

export function remainingSeconds(run: TimedRun, now = Date.now()/1000): number | null {
  const timing = run.progress_timing;
  const sequence = timing?.sequence;
  if (sequence && run.status === "running") {
    const end = sequence.finish_at;
    return end !== null && Number.isFinite(end) && end > now ? end - now : null;
  }
  const stage = timing?.stage;
  if (stage && run.status==='running') {
    const {completed,total,last_at,seconds_per_stage} = stage;
    if (!Number.isInteger(completed) || !Number.isInteger(total) || completed<=0 || completed>=total ||
        last_at===null || !Number.isFinite(last_at) || seconds_per_stage===null || !Number.isFinite(seconds_per_stage) || seconds_per_stage<=0) return null;
    const age = now - last_at;
    const currentPeriod = age < seconds_per_stage ? seconds_per_stage : stage.longest_stage;
    if (age < 0 || !currentPeriod || !Number.isFinite(currentPeriod) || age >= currentPeriod) return null;
    return (total - completed - 1) * seconds_per_stage + currentPeriod - age;
  }
  const estimate = timing?.estimate;
  if (estimate && active.has(run.status)) {
    if ((estimate.scope ?? "run") !== "run") return null;
    if (estimate.eta_seconds === null || !Number.isFinite(estimate.eta_seconds) || estimate.eta_seconds < 0 ||
        !Number.isFinite(estimate.observed_at)) return null;
    const age = Math.max(0, now - estimate.observed_at);
    if (estimate.source === "log" && age > Math.max(120, estimate.eta_seconds + 60)) return null;
    const rem = estimate.eta_seconds - age;
    if (rem > 0) return rem;
    return age <= estimate.eta_seconds + 30 ? 0 : null;
  }
  if (!active.has(run.status) || !timing ||
      timing.target_tokens===undefined || !Number.isFinite(timing.target_tokens) || timing.target_tokens <= 0 ||
      !valid(timing.first_train) || !valid(timing.first_eval) || !valid(timing.latest)) return null;
  const anchor = timing.first_eval.elapsed_s >= timing.first_train.elapsed_s
    ? timing.first_eval : timing.first_train;
  const tokens = timing.latest.tokens - anchor.tokens;
  const elapsed = timing.latest.elapsed_s - anchor.elapsed_s;
  if (tokens <= 0 || elapsed <= 0) return null;
  const remaining = Math.max(0, timing.target_tokens - timing.latest.tokens) * elapsed / tokens;
  return Number.isFinite(remaining) ? remaining : null;
}

function shortDuration(seconds: number): string {
  const minutes = seconds === 0 ? 0 : Math.max(1, Math.round(seconds / 60));
  return minutes >= 60
    ? `${Math.floor(minutes / 60)}h${String(minutes % 60).padStart(2, "0")}m`
    : `${minutes}m`;
}

export function remainingLabel(run: TimedRun, now = Date.now()/1000): string | null {
  if (!active.has(run.status)) return null;
  if (run.progress_timing?.sequence?.finished) return "收尾中";
  const estimate = run.progress_timing?.estimate;
  if (estimate) {
    if (estimate.finished) return "收尾中";
    const age = Number.isFinite(estimate.observed_at) ? Math.max(0, now - estimate.observed_at) : Infinity;
    if (estimate.source === "history") {
      if (estimate.overrun || estimate.eta_seconds === null || !Number.isFinite(estimate.eta_seconds)) {
        return "已超历史中位耗时";
      }
      const rem = estimate.eta_seconds - age;
      if (rem <= 0) return estimate.calibrated ? "收尾中" : "已超历史中位耗时";
      return estimate.calibrated ? `约 ${shortDuration(rem)}` : `约 ${shortDuration(rem)}（历史参考）`;
    }
    if ((estimate.scope ?? "run") === "phase") {
      if (estimate.eta_seconds === null || !Number.isFinite(estimate.eta_seconds) || estimate.eta_seconds < 0 ||
          !Number.isFinite(estimate.observed_at) || age > Math.max(120, estimate.eta_seconds + 60)) {
        return "待更新（本阶段）";
      }
      return `约 ${shortDuration(Math.max(0, estimate.eta_seconds - age))}（本阶段）`;
    }
    const sec = remainingSeconds(run, now);
    if (sec === null) return "估算中";
    return estimate.source === "protocol" ? shortDuration(sec) : `约 ${shortDuration(sec)}`;
  }
  const bar = run.progress_timing?.bar;
  if (bar && run.status === "running") {
    if (bar.seconds === null || !Number.isFinite(bar.seconds) || bar.seconds < 0 ||
        now - bar.observed_at > Math.max(120, bar.seconds + 60)) return "待更新（本阶段）";
    return `约 ${shortDuration(bar.seconds)}（本阶段）`;
  }
  const seconds = remainingSeconds(run,now);
  const stage = run.progress_timing?.stage;
  if (stage && run.status==='running' && seconds===null) {
    if (stage.completed===stage.total) return '回测完成，正在收尾';
    if (stage.seconds_per_stage && stage.last_at && now-stage.last_at>=stage.seconds_per_stage)
      return '当前阶段超过近期最长耗时（已回测 '+stage.completed+'/'+stage.total+'）';
    return '等待完整阶段计时（已回测 '+stage.completed+'/'+stage.total+'）';
  }
  if (seconds === null) return "估算中";
  const duration = shortDuration(seconds);
  return stage ? '约 '+duration+'（已回测 '+stage.completed+'/'+stage.total+'）' : duration;
}
