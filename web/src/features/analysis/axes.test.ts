import { describe, expect, it } from "vitest";
import { curveAxes, normalizeAxis } from "./axes";
import { chartConfiguration } from "./ExperimentChart";

describe("spatial chart axes", () => {
  it("offers only tokens, L and L&T and migrates old axes", () => {
    expect(curveAxes.map((x) => x.value)).toEqual(["tokens", "layer", "layer_tick"]);
    for (const xAxis of ["step", "elapsed_s"]) {
      expect(normalizeAxis({ xAxis, xLabel: "old", xMax: 999 })).toEqual({ xAxis: "tokens", xLabel: "Trained tokens (B)", xRangeVersion: 1, xMin: undefined, xMax: undefined });
    }
  });
  it("migrates the old token bounds once, preserving manual ranges", () => {
    const old = { xAxis: "tokens", xLabel: "tokens", xMin: 0, xMax: 10.75 };
    expect(normalizeAxis(old)).toMatchObject({ xMin: undefined, xMax: undefined, xRangeVersion: 1 });
    expect(normalizeAxis({ ...old, xMax: 2 }).xMax).toBe(2);
    expect(normalizeAxis({ ...old, xRangeVersion: 1 }).xMax).toBe(10.75);
  });
  it("aligns application labels across experiments with different tick counts", () => {
    const settings = { metric: "backbone_ca_cosine", xAxis: "layer_tick", title: "", xLabel: "", yLabel: "", xScale: "linear", yScale: "linear", width: 1000, height: 700, pixelRatio: 1 } as const;
    const config = chartConfiguration([
      { id: "a", name: "a", points: [{x: 1, y: -.2, label: "L1T1"}, {x: 2, y: -.3, label: "L1T2"}, {x: 1001, y: -.4, label: "L2T1"}] },
      { id: "b", name: "b", points: [{x: 1, y: -.1, label: "L1T1"}, {x: 1001, y: -.2, label: "L2T1"}] },
    ], settings);
    expect(config.data.datasets[1].data).toEqual([{x: 1, y: -.1}, {x: 3, y: -.2}]);
    const scale = { ticks: [] };
    config.options.scales.x.afterBuildTicks!(scale);
    expect(scale.ticks).toEqual([{value: 1}, {value: 2}, {value: 3}]);
  });
});
