import { RotateCcw } from "lucide-react";

export type TitleSettings = { metric: string; title?: string; titlePrefix?: string; titleOverrides?: Record<string, string> };
export function normalizeChartTitle<T extends TitleSettings>(settings: T) {
  // A legacy title is preserved whole, without guessing which words name a metric.
  const titlePrefix = settings.titlePrefix ?? settings.title ?? "";
  const titleOverrides = settings.titleOverrides ?? {};
  const suffix = titleOverrides[settings.metric] ?? `${settings.metric} 图`;
  return { ...settings, titlePrefix, titleOverrides, title: [titlePrefix.trim(), suffix.trim()].filter(Boolean).join(" ") };
}

export function ChartTitleInputs({ metric, settings, onChange }: {
  metric: string;
  settings: TitleSettings;
  onChange: (patch: Pick<TitleSettings, "titlePrefix" | "titleOverrides">) => void;
}) {
  const normalized = normalizeChartTitle({ ...settings, metric });
  const overrides = normalized.titleOverrides;
  return <div className="chart-title-inputs">
    <label>标题前缀<input aria-label="标题前缀" value={normalized.titlePrefix}
      onChange={(event) => onChange({ titlePrefix: event.target.value })} /></label>
    <label>指标标题<input aria-label="指标标题" value={overrides[metric] ?? `${metric} 图`}
      onChange={(event) => onChange({ titleOverrides: { ...overrides, [metric]: event.target.value } })} /></label>
    <button className="icon" aria-label="还原当前指标标题" title="还原当前指标标题"
      disabled={!Object.hasOwn(overrides, metric)} onClick={() => {
        const next = { ...overrides };
        delete next[metric];
        onChange({ titleOverrides: next });
      }}><RotateCcw size={15} /></button>
  </div>;
}
