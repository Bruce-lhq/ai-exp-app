import { describe, expect, it } from "vitest";
import { remainingLabel, remainingSeconds, type ProgressTiming } from "./eta";

const timing = (): ProgressTiming => ({
  target_tokens: 5e9,
  first_train: { tokens: 1e7, elapsed_s: 300 },
  first_eval: { tokens: 5e7, elapsed_s: 900 },
  latest: { tokens: 2e9, elapsed_s: 21600 },
});
const run = (progress_timing = timing(), status = "running") => ({ status, progress_timing });

describe("client-side remaining time", () => {
  it("uses the later first eval completion and its corresponding token position", () => {
    expect(remainingSeconds(run())).toBeCloseTo((5e9 - 2e9) * (21600 - 900) / (2e9 - 5e7));
    expect(remainingLabel(run())).toBe("8h51m");
  });
  it("matches the user's original example when eval completed at the first train point", () => {
    const t = timing(); t.first_eval = t.first_train;
    expect(remainingSeconds(run(t))).toBeCloseTo(32110.5527638191);
    expect(remainingLabel(run(t))).toBe("8h55m");
  });
  it("waits for an eval, then for a later point with token progress", () => {
    expect(remainingLabel(run({ ...timing(), first_eval: null }))).toBe("估算中");
    expect(remainingLabel(run({ ...timing(), latest: timing().first_eval }))).toBe("估算中");
  });
  it("uses the first train when validation ran before any training", () => {
    const t = timing(); t.first_eval = { tokens: 0, elapsed_s: 100 };
    expect(remainingLabel(run(t))).toBe("8h55m");
  });
  it("works with a new attempt's elapsed time and resumed absolute tokens", () => {
    expect(remainingSeconds(run({ target_tokens: 5e9,
      first_train: { tokens: 2e9, elapsed_s: 60 },
      first_eval: { tokens: 2.05e9, elapsed_s: 120 },
      latest: { tokens: 2.1e9, elapsed_s: 180 } }))).toBe(3480);
  });
  it.each(["paused", "completed", "failed", "queued", "external_exited"])("hides ETA for %s", status => {
    expect(remainingLabel(run(timing(), status))).toBeNull();
  });
  it("uses complete task stages when TRACE has no token target", () => {
    const stage = { completed: 2, total: 4, last_at: 1000, seconds_per_stage: 600, longest_stage: 900 };
    expect(remainingLabel(run({ stage }), 1120)).toBe("约 18m（已回测 2/4）");
    expect(remainingSeconds(run({ stage }), 1630)).toBe(870);
    expect(remainingLabel(run({ stage }), 1950)).toContain("超过近期最长耗时");
    expect(remainingLabel(run({ stage: { ...stage, completed: 4 } }), 1120)).toContain("正在收尾");
    expect(remainingLabel(run({ stage: { ...stage, seconds_per_stage: null } }), 1120)).toContain("等待完整阶段");
    expect(remainingLabel(run({ stage }, "completed"), 1120)).toBeNull();
  });
  it("also estimates terminal-launched experiments locally", () => {
    expect(remainingLabel(run(timing(), "external_running"))).toBe("8h51m");
  });
  it("does not trust an old server-calculated remaining value", () => {
    expect(remainingLabel({ status: "running", ...{ remaining: "1m" } })).toBe("估算中");
  });
  it("rejects invalid or reset counters without showing NaN or a negative ETA", () => {
    for (const latest of [{ tokens: 1, elapsed_s: 5 }, { tokens: NaN, elapsed_s: 10 },
      { tokens: 2e9, elapsed_s: Infinity }, { tokens: -1, elapsed_s: 2000 }])
      expect(remainingLabel(run({ ...timing(), latest }))).toBe("估算中");
    expect(remainingLabel(run({ ...timing(), target_tokens: Infinity }))).toBe("估算中");
    expect(remainingLabel(run({ ...timing(), latest: { tokens: 5e9, elapsed_s: 50000 } }))).toBe("0m");
  });
});

it("labels a logged bar estimate as phase-local and leaves whole-run ETA unknown", () => {
  const r = run({bar:{observed_at:1700000000,seconds:5000}});
  expect(remainingSeconds(r)).toBeNull();
  expect(remainingLabel(r, 1700000001)).toBe("约 1h23m（本阶段）");
  expect(remainingLabel(r,1700006000)).toBe("待更新（本阶段）");
  expect(remainingLabel(run({bar:{observed_at:1700000000,seconds:null}}))).toBe("待更新（本阶段）");
});

it("shows whole-sequence ETA while Long-15 is performing its final tests", () => {
  const seq = run({sequence: {finish_at: 2000, finished: false}});
  expect(remainingLabel(seq, 1640)).toBe("6m");
  expect(remainingSeconds(seq, 2001)).toBeNull();
  expect(remainingLabel(run({sequence:{finish_at:null,finished:true}}))).toBe("收尾中");
});

describe("unified progress_timing.estimate", () => {
  it("renders protocol, metrics, phase log, and history estimates with live countdown", () => {
    const proto = run({ estimate: { eta_seconds: 600, observed_at: 1000, scope: "run", source: "protocol" } });
    expect(remainingSeconds(proto, 1060)).toBe(540);
    expect(remainingLabel(proto, 1060)).toBe("9m");

    const metrics = run({ estimate: { eta_seconds: 900, observed_at: 1000, scope: "run", source: "metrics" } });
    expect(remainingLabel(metrics, 1120)).toBe("约 13m");

    const phase = run({ estimate: { eta_seconds: 300, observed_at: 1000, scope: "phase", source: "log" } });
    expect(remainingSeconds(phase, 1060)).toBeNull();
    expect(remainingLabel(phase, 1060)).toBe("约 4m（本阶段）");
    expect(remainingLabel(phase, 2000)).toBe("待更新（本阶段）");

    const hist = run({ estimate: { eta_seconds: 720, observed_at: 1000, scope: "run", source: "history" } });
    expect(remainingLabel(hist, 1120)).toBe("约 10m（历史参考）");
    expect(remainingLabel(hist, 1800)).toBe("已超历史中位耗时");

    const done = run({ estimate: { eta_seconds: null, observed_at: 1000, scope: "run", source: "protocol", finished: true } });
    expect(remainingLabel(done, 1010)).toBe("收尾中");
  });
});
