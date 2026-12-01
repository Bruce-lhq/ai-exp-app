export const curveAxes = [
  { value: "tokens", label: "训练 tokens", title: "Trained tokens (B)" },
  { value: "layer", label: "L", title: "Layers" },
  { value: "layer_tick", label: "L&T", title: "Layers / ticks" },
];
export const axisTitle = (axis: string) => curveAxes.find((item) => item.value === axis)?.title || curveAxes[0].title;
export function normalizeAxis<T extends { xAxis: string; xLabel: string; xMin?: number; xMax?: number; xRangeVersion?: 1 }>(settings: T): T {
  const valid = curveAxes.some((axis) => axis.value === settings.xAxis);
  const legacyBounds = settings.xRangeVersion !== 1 && settings.xAxis === "tokens" && settings.xMin === 0 && settings.xMax === 10.75;
  return { ...settings, xRangeVersion: 1,
    ...(!valid ? { xAxis: "tokens", xLabel: axisTitle("tokens") } : {}),
    ...(!valid || legacyBounds ? { xMin: undefined, xMax: undefined } : {}) };
}
export function snapshotCaption(series: { name: string; snapshot_tokens?: number }[]) {
  return series.filter((s) => Number.isFinite(s.snapshot_tokens)).map((s) =>
    `${s.name} @${((s.snapshot_tokens || 0)/1e9).toPrecision(3)}B`).join("；");
}
