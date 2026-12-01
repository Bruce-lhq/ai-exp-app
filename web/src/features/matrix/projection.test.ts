import { describe, expect, it } from "vitest";
import { initialFilters, projectMatrix, type Catalog, type Filters, type Observation } from "./projection";

const catalog = (): Catalog => ({
  version: 1,
  tasks: [{ id: "t", label: "TRACE", orders: ["primary", "appendix"] },
    { id: "l", label: "Long-15", orders: ["pp8", "pp9", "pp10"] }],
  models: [{ id: "a", label: "A" }, { id: "b", label: "B" }, { id: "c", label: "C" }],
  scales: ["r8", "r138"],
  records: [],
  defaults: [{ task: "t", model: "a", scale: "r8", param: "base", lr: .001 },
    { task: "l", model: "a", scale: "r8", param: "base", lr: .01 }],
});
function put(c: Catalog, score: number, patch: Partial<Observation> = {}) {
  c.records.push({ split: "dev", seed: 42, task: "t", order: "primary", model: "a",
    scale: "r8", param: "base", lr: .001, metrics: { AA: score }, source: "run-" + c.records.length, ...patch });
}
function view(c: Catalog, f: Partial<Filters> = {}) {
  return projectMatrix(c, { ...initialFilters(c), ...f });
}
describe("result matrix", () => {
  it("uses the selected LR per benchmark, native primary order, and complete task mean", () => {
    const c = catalog();
    put(c, 20);
    put(c, 99, { lr: .01 });
    expect(view(c).rows[0].cells[2].value).toBeNull();
    put(c, 60, { task: "l", order: "pp8", lr: .01 });
    const m = view(c, { task: "t" });
    expect(m.rankKey).toBe("avg");
    expect(m.rows[0].cells.map(v => v.value)).toEqual([20, 60, 40]);
    expect(m.rows[0].cells[2].sources).toHaveLength(2);
  });
  it("averages native orders per benchmark, then pairs benchmarks within seed before sample SD", () => {
    const c = catalog();
    for (const [idx, t] of c.tasks.entries()) {
      for (const [j, order] of t.orders.entries()) {
        for (const seed of [42, 43, 44]) {
          if (seed === 43 && idx === 1 && j === 2) continue;
          put(c, (seed - 42) * 10 + j * 10, { task: t.id, lr: c.defaults[idx].lr, order, seed, split: "test" });
        }
      }
    }
    const m = view(c, { split: "test", x: "metric", order: "avg", seed: "avg" });
    expect(m.rows[0].cells[0]).toMatchObject({ value: 17.5, n: 2 });
    expect(m.rows[0].cells[0].sd).toBeCloseTo(Math.sqrt(200));
    expect(m.columns.map(c => c.key)).toEqual(["AA", "BWT", "FT", "AFR"]);
    expect(m.rows[0].cells[2].value).toBeNull();
  });
  it("requires two distinct seeds, includes real zeros, and keeps split/scale separate", () => {
    const c = catalog();
    put(c, 90, { split: "dev", seed: 43 });
    put(c, 90, { split: "test", seed: 43, scale: "r138" });
    put(c, 0, { split: "test" });
    let m = view(c, { split: "test", x: "seed", task: "t" });
    expect(m.rows[0].cells.map(c => c.value)).toEqual([0, null, null, null]);
    put(c, 20, { split: "test", seed: 44 });
    m = view(c, { split: "test", x: "seed", task: "t" });
    expect(m.rows[0].cells[3]).toMatchObject({ value: 10, n: 2 });
    expect(m.rows[0].cells[3].sd).toBeCloseTo(Math.sqrt(200));
  });
  it("only includes available LRs per row and separates variants from LR", () => {
    const c = catalog();
    put(c, 1); put(c, 2, { lr: .0001 }); put(c, 7, { model: "b", lr: .07 });
    let m = view(c, { x: "lr", task: "t" });
    expect(m.rows.map(r => r.cells.map(c => [c.lr, c.value]))).toEqual([[[.0001, 2], [.001, 1]], [[.07, 7]], [[undefined, null]]]);
    put(c, 9, { param: "lambda=1" });
    m = view(c, { x: "lr", y: "param", model: "a", task: "t" });
    expect(m.rows.map(r => [r.label,r.cells.length])).toEqual([["base",2],["lambda=1",1]]);
    expect(view(c).rows[1].cells[0].value).toBeNull(); // B has a trial but no selected rate.
  });
  it("respects family preferences, signed scores, sort direction and missing last", () => {
    const c = catalog();
    c.defaults.push({ ...c.defaults[0], param: "selected", preferred: true }, { ...c.defaults[0], model: "b" });
    put(c, 9, { split: "test", metrics: { AA: 9, BWT: -4 } });
    put(c, 90, { split: "test", param: "selected", metrics: { AA: 90, BWT: -7 } });
    put(c, 60, { split: "test", model: "b", metrics: { AA: 60, BWT: -2 } });
    const opts: Partial<Filters> = { x: "metric", split: "test", task: "t", rank: "BWT" };
    expect(view(c, opts).rows.map(r => r.label)).toEqual(["B", "A", "C"]);
    expect(view(c, { ...opts, ascending: true }).rows.map(r => r.label)).toEqual(["A", "B", "C"]);
    expect(view(c, { ...opts, rank: "default" }).rows[0].cells[0].value).toBe(90);
  });
});

it("distinguishes a measured zero, unsubmitted, unfinished optimization, and live runs", () => {
  const c = catalog();
  put(c, 0);
  put(c, 8, { model: "b", lr: .072 });
  expect(view(c).rows.map(row => [row.cells[0].value, row.cells[0].status]))
    .toEqual([[0, undefined], [null, "LR NOT OPTIM"], [null, "NOT RUN"]]);
  c.activity = [{ split: "dev", seed: 42, task: "t", order: "primary", model: "b", scale: "r8", param: "base",
    lr: .08, machine: "a100", run_id: "scan", status: "running" }];
  expect(view(c).rows[1].cells[0].status).toBe("A100 RUNNING");
  c.activity[0].status = "queued";
  const b = view(c, { x: "lr", task: "t" }).rows[1];
  expect(b.cells.map(v => [v.lr, v.value, v.status])).toEqual([[.072, 8, undefined], [.08, null, "A100 QUEUED"]]);
  expect(view(c, {split:"test"}).rows[1].cells[0].status).toBe("NOT RUN");
  c.activity[0].status = "unknown";
  expect(view(c).rows[1].cells[0].status).toBe("AWAITING STATUS");
  c.activity[0].status = "queued";
  c.activity[0].stale = true;
  expect(view(c).rows[1].cells[0]).toMatchObject({ status: "A100 QUEUED", reason: expect.stringContaining("上次确认") });
  c.activity[0].status = "submitting";
  expect(view(c).rows[1].cells[0].status).toBe("A100 CONNECTING");
  c.unavailable = [{ model:"c", scale:"r8", task:"t", reason:"Rank exceeds supported dimension" }];
  expect(view(c).rows[2].cells[0]).toMatchObject({status:"N/A",reason:"Rank exceeds supported dimension"});
  expect(view(c, { order:"3" }).rows[0].cells[0].status).toBe("N/A");
});

it("marks partly measured aggregates and distinguishes a missing metric from an unrun test", () => {
  const c = catalog();
  put(c, 0, {split:"test"});
  expect(view(c, {split:"test"}).rows[0].cells[2].status).toBe("PARTIAL");
  expect(view(c, {split:"test", x:"metric", task:"t"}).rows[0].cells[2].status).toBe("NOT MEASURED");
  expect(view(c, {split:"test", x:"seed", task:"t"}).rows[0].cells[3].status).toBe("NOT RUN");
});

it("shows ongoing searches without guessing their next rate and preserves supported empty parameter rows", () => {
  const c = catalog();
  put(c, 8, {model: "b", lr: .072});
  c.activity = [{ split: "dev", seed: 42, task: "t", order: "primary", model: "b", scale: "r8", param: "base",
    machine: "rtx3090", run_id: "sweep", status: "running" }];
  const row = view(c, {x: "lr", task: "t"}).rows[1];
  expect(row.cells.map(cell => [cell.lr, cell.value, cell.status])).toEqual([[.072, 8, undefined], [undefined, null, "RTX3090 RUNNING"]]);
  const unseen = view(c, {x: "lr", y: "param", model: "c", scale: "r138", task: "t"});
  expect(unseen.rows[0].cells[0].status).toBe("NOT RUN");
  expect(unseen.columns).toHaveLength(0);
});

it("keeps alternate live rates with their own run, seed, and slot across numeric and incomplete averages", () => {
  const c = catalog();
  const run = { split: "test" as const, seed: 42, task: "t", order: "primary", model: "a", scale: "r8", param: "base",
    machine: "a100", run_id: "parent", status: "running" as const };
  c.activity = [run, { ...run, lr: .0001, slot: "current" }, { ...run, lr: .0002, status: "queued", slot: "waiting" },
    { ...run, run_id: "other-sweep", seed: 44 }, { ...run, lr: .005, param: "unrelated" }];
  put(c, 20, { split: "test" }); put(c, 60, {split: "test", seed: 43});
  for (const x of ["seed", "task", "order", "metric"] as const) {
    const cells = view(c, { split: "test", seed: "avg", x, task: "t" }).rows[0].cells;
    const summary = cells.find(cell => cell.activity?.length === 3);
    expect(summary?.activity?.map(a => [a.status, a.lr, a.seed])).toEqual([
      ["running", .0001, 42], ["running", undefined, 44], ["queued", .0002, 42],
    ]);
  }
  const matrix = view(c, { split: "test", seed: "avg", x: "metric", task: "t" });
  expect(matrix.rows[0].cells[0]).toMatchObject({value: 40, n: 2});
  const lr = view(c, { split: "test", seed: "avg", x: "lr", task: "t" });
  expect(lr.rows[0].cells.filter(c => c.lr === undefined)).toHaveLength(1);
  expect(lr.rows[0].cells.at(-1)?.activity?.[0].run_id).toBe("other-sweep");
});

it("shows the chosen pending trial at its own learning rate while other sweep rates keep their distinct states", () => {
  const c = catalog();
  Object.assign(c.defaults[0], { lr: .003, selection: "manual" });
  const r = { split: "dev" as const, seed: 42, task: "t", order: "primary", model: "a", scale: "r8", param: "base", machine: "a100" };
  c.activity = [{ ...r, lr:.001, status:"running",run_id:"first" }, { ...r, lr:.003,status:"queued",run_id:"chosen" }];
  expect(view(c).rows[0].cells[0]).toMatchObject({ status:"A100 QUEUED", activity:[{lr:.003}] });
  expect(view(c, {x:"lr",task:"t"}).rows[0].cells.map(v => v.status)).toEqual(["A100 RUNNING","A100 QUEUED"]);
});
