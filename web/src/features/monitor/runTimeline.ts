import type { Series } from "../analysis/ExperimentChart";

type Row = Record<string, any>;
const finite = (n: unknown): n is number => typeof n === "number" && Number.isFinite(n);
const taskScore = /^(?:eval|test)\/(.+)\/(primary|accuracy|exact_match)$/;

export function jsonRows(text: string): Row[] {
  return text.split("\n").flatMap(line => {
    if (!line.trimStart().startsWith("{")) return [];
    try {
      const obj = JSON.parse(line);
      return obj && typeof obj === "object" && !Array.isArray(obj) ? [obj] : [];
    } catch { return []; }
  });
}

export function runTimeline(log: string, tail: Row[], result?: Row, progress?: Row) {
  const fromLog = jsonRows(log);
  tail = tail.filter(row => row && typeof row === "object" && !Array.isArray(row));
  const loss: Series = { id: "training", name: "正式训练 loss", points: [] };
  const ppl: Series = { id: "validation", name: "验证 PPL", points: [] };
  const calibration: Series[] = [];
  const values = new Map<string, Map<number, number>>();
  const accuracies = new Map<string, Map<number, number>>();
  const stageSteps = new Map<number, number>();
  const setScore = (target: typeof values, task: string, stage: number, score: unknown) => {
    if (!finite(score) || score < 0 || score > 1 || !Number.isInteger(stage) || stage < 0) return;
    if (!target.has(task)) target.set(task, new Map());
    target.get(task)!.set(stage, 100 * score);
  };
  let trial: Series | undefined;
  const isLoss = (r: Row) => finite(r.step ?? r.optimizer_step) && finite(r.train_loss ?? (r.event === "train" ? r.loss : null));
  // The launch log normally echoes the metric stream. Use one source per signal to avoid double counting.
  for (const r of (fromLog.some(isLoss) ? fromLog : tail)) {
    if (finite(r.calibration_lr) && trial) { trial.name = '校准 lr=' + r.calibration_lr; trial = undefined; }
    if (!isLoss(r)) continue;
    const point = { x: r.step ?? r.optimizer_step, y: r.train_loss ?? r.loss };
    if (r.phase !== "calibration") { loss.points.push(point); continue; }
    if (!trial || point.x <= trial.points[trial.points.length - 1].x) {
      trial = { id: "calibration-" + calibration.length, name: "校准 " + (calibration.length + 1), points: [] };
      calibration.push(trial);
    }
    trial.points.push(point);
  }
  const v = (r: Row) => finite(r.val_ppl) && finite(r.tokens_seen);
  for (const r of (fromLog.some(v) ? fromLog : tail)) if (v(r)) ppl.points.push({ x:r.tokens_seen, y:r.val_ppl });
  let elapsed: number | undefined;
  let lastStage: number | undefined;
  for (const r of [...fromLog, ...tail]) {
    if (finite(r.elapsed_s) && r.elapsed_s >= 0) elapsed = Math.max(elapsed ?? 0, r.elapsed_s);
    if (!Number.isInteger(r.stage) || r.stage < 0) continue;
    lastStage = Math.max(lastStage ?? 0,r.stage);
    if (finite(r.step) && r.phase !== 'train') stageSteps.set(r.stage, r.step);
    for (const [key, score] of Object.entries(r)) {
      const match = key.match(taskScore);
      if (match) setScore(match[2] === 'primary' ? values : accuracies, match[1], r.stage, score);
    }
  }
  const learning = result ?? progress;
  for (const [stage, tasks] of Object.entries(learning?.matrix ?? {})) {
    for (const [task, record] of Object.entries(tasks ?? {})) {
      const r = record as Row | null;
      setScore(values, task, Number(stage), r?.primary);
      setScore(accuracies, task, Number(stage), r?.accuracy ?? r?.exact_match);
    }
  }
  for (const [stage, tasks] of Object.entries(learning?.eval ?? {})) {
    for (const [task, record] of Object.entries(tasks ?? {})) {
      const r = record as Row | null;
      if (!r || !Number.isInteger(r.correct) || !Number.isInteger(r.n) || r.n <= 0) continue;
      setScore(values, task, Number(stage), r.correct / r.n);
      setScore(accuracies, task, Number(stage), r.correct / r.n);
    }
  }
  const steps = result?.steps;
  const names = learning?.order;
  const order: string[] = Array.isArray(names) && names.every(t => typeof t === 'string' && t.length) && new Set(names).size === names.length ? names : [];
  if (order.length && finite(steps)) stageSteps.set(order.length, steps);
  const toSeries = (table: typeof values): Series[] => [...table].map(([task, records]) => ({
    id: task, name: task, points: [...records].sort(([a],[b]) => a-b).map(([x,y]) => ({x,y})),
  }));
  const scores = toSeries(values);
  return {loss,ppl,calibration,scores,accuracies:toSeries(accuracies),stageSteps,order,lastStage,elapsed:finite(result?.elapsed_s) ? result.elapsed_s : elapsed};
}

export function taskLabel(id: string) {
  return /^task\d+_/.test(id) ? id.replace(/^task\d+_/, '').replaceAll('_', ' ') : id;
}

export function learnedTaskCurves(order: string[], scores: Series[], average: boolean): Series[] {
  const byTask = new Map(scores.map(s => [s.id, s.points]));
  const learned = order.map((id, i) => ({
    id, name: taskLabel(id), taskIndex:i, points: (byTask.get(id) ?? []).filter(p => p.x >= i + 1 && p.x <= order.length),
  }));
  if (!average) return learned.filter(s => s.points.length);
  const mean: Series = {id:'stage-average', name:'已学任务均值', points:[]};
  for (let stage = 1; stage <= order.length; stage++) {
    const points = learned.slice(0,stage).flatMap(s => s.points.filter(p => p.x === stage));
    if (points.length === stage) mean.points.push({x:stage, y:points.reduce((sum,p) => sum+p.y,0)/stage});
  }
  return mean.points.length ? [mean] : [];
}

export function durationLabel(value: number) {
  const s = Math.round(value);
  return [s>=3600 ? Math.floor(s/3600)+'小时' : '', s>=60 ? Math.floor(s%3600/60)+'分' : '', s%60+'秒'].join('');
}
