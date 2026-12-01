// Format structured progress for display without changing downloaded raw logs.
const count = (n: number) => {
  for (const [unit, scale] of [["B", 1e9], ["M", 1e6], ["K", 1e3]] as const)
    if (Math.abs(n) >= scale) return `${(n / scale).toFixed(2)}${unit}`;
  return String(Math.trunc(n));
};
const elapsed = (n: number) => {
  const s = Math.max(0, Math.floor(n)), h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
  return h ? `${h}h${String(m).padStart(2, "0")}m` : m ? `${m}m` : `${s}s`;
};
export function formatExperimentLog(text: string, total?: number, totalSteps?: number): string {
  let val: number | undefined, speed: number | undefined, previous: number | undefined;
  let tokens = 0, seconds = 0, steps = 0, lastTrain: any, anchored = false;
  const interval = total && totalSteps ? Math.max(1, Math.round(10000 * totalSteps / total)) : undefined;
  const output: string[] = [];
  const progress = (row: any) => {
    const rate = speed === undefined ? "NA tok/s" : speed >= 1000 ? `${(speed / 1000).toFixed(2)}K tok/s` : `${speed.toFixed(0)} tok/s`;
    return `  ${count(row.tokens_seen)}${total ? `/${count(total)}` : ""} val_ppl=${val === undefined ? "NA" : val.toFixed(3)} (${rate}, ${elapsed(row.elapsed_s)})`;
  };
  const flush = (row: any) => {
    if (seconds > 0) speed = tokens / seconds;
    output.push(progress(row)); tokens = 0; seconds = 0; steps = 0; lastTrain = undefined;
  };
  for (const line of text.split("\n")) {
    let row: any;
    try { row = JSON.parse(line); } catch { output.push(line); continue; }
    if (!row || typeof row !== "object" || typeof row.elapsed_s !== "number") { output.push(line); continue; }
    if (typeof row.val_ppl === "number") val = row.val_ppl;
    if (row.console === false) continue;
    if (typeof row.message === "string" && (typeof row.console === "boolean" || typeof row.tokens_seen !== "number")) {
      output.push(row.message); continue;
    }
    if (row.event === "config" && typeof row.trainable_parameters === "number") {
      output.push(`CONFIG: total_parameters=${count(row.total_parameters)} trainable_parameters=${count(row.trainable_parameters)} | tokens=response/EOS`); continue;
    }
    if (typeof row.tokens_seen !== "number") { output.push(line); continue; }
    if (row.event === "train") {
      if (row.optimizer_step === 1) { previous = 0; anchored = true; }
      const delta = previous === undefined ? 0 : row.tokens_seen - previous;
      const rate = row.step_tokens_per_second ?? row.tokens_per_second;
      const duration = row.train_seconds ?? (rate > 0 ? delta / rate : 0);
      previous = row.tokens_seen; lastTrain = row;
      if (delta > 0 && duration > 0) { tokens += delta; seconds += duration; steps++; }
      if (anchored && (interval ? steps >= interval : tokens >= 10000)) flush(row);
      continue;
    }
    if (row.event === "validation") {
      if (!seconds && typeof row.tokens_per_second === "number") speed = row.tokens_per_second;
      flush(row); previous = row.tokens_seen; anchored = true; continue;
    }
    if (row.event === "completed" || row.event === "stopped") {
      if (seconds && lastTrain) flush(lastTrain);
      output.push(row.event === "completed" ? `done: ${count(row.tokens_seen)}${val === undefined ? "" : `\nFinal: val_ppl=${val.toFixed(3)}`}` : `stopped: ${count(row.tokens_seen)} (step=${row.optimizer_step})`);
      continue;
    }
    output.push(typeof row.message === "string" ? row.message : line);
  }
  return output.join("\n");
}
