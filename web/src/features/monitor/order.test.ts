import { expect, it } from "vitest";
import { orderMonitorRuns } from "./order";
import type { Run } from "../../app/api";

it("orders running by the latest attempt, queued by queue position, and other records newest first", () => {
  const runs = [
    { id: "old", status: "completed", created_at: 1 },
    { id: "resumed", status: "running", created_at: 2, attempt_started_at: 100 },
    { id: "q1", status: "queued", created_at: 50 },
    { id: "q2", status: "queued", created_at: 10 },
    { id: "active", status: "running", created_at: 80, attempt_started_at: 90 },
    { id: "recent", status: "failed", created_at: 99 },
    { id: "starting", status: "starting", attempt_started_at: 110 },
  ].map(run => ({ ...run, display_name: run.id }));
  const before = JSON.stringify(runs);
  expect(orderMonitorRuns(runs, [runs[3], runs[2]]).map(r => r.id))
    .toEqual(["starting", "resumed", "active", "q2", "q1", "recent", "old"]);
  expect(JSON.stringify(runs)).toBe(before);
});

it("uses attempt history and ISO timestamps and reverses insertion order when dates are unavailable", () => {
  const runs = [
    { id: "old", status: "paused" }, { id: "new", status: "paused" },
    { id: "a", status: "external_running", started_at: "2026-10-29T00:00:00Z" },
    { id: "b", status: "stopping", attempts: [{ started_at: "2026-10-29T01:00:00Z" }] },
  ].map(run => ({ ...run, display_name: run.id }));
  expect(orderMonitorRuns(runs, [] as Run[]).map(r => r.id)).toEqual(["b", "a", "new", "old"]);
});
