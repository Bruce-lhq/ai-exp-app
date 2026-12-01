import { describe, expect, it } from "vitest";
import { curveMetricOptions } from "./metrics";

describe("state update curve options", () => {
  it("exposes the three updates alongside the legacy CA metric in both chart menus", () => {
    const options = curveMetricOptions(["updates/L01/T01/backbone_update_rms", "ca/L01/T01/update_rms", "best_val_ppl", "tok/s"]);
    expect(options).toEqual(expect.arrayContaining(["update_rms", "backbone_update_rms", "ca_update_rms", "total_update_rms"]));
    expect(options).not.toContain("updates/L01/T01/backbone_update_rms");
    expect(options).not.toContain("ca/L01/T01/update_rms");
    expect(options).not.toContain("best_val_ppl");
    expect(options).not.toContain("tok/s");
  });
});

it("offers all update cosines", () => {
  expect(curveMetricOptions([])).toEqual(expect.arrayContaining(["backbone_total_cosine", "backbone_ca_cosine", "ca_total_cosine"]));
});
