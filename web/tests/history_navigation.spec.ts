import { expect, test } from "@playwright/test";

for (const phone of [false, true]) {
test(`history actions replace plot and monitor selections on ${phone ? "phone" : "desktop"}`, async ({ page }) => {
  if (phone) await page.setViewportSize({ width: 390, height: 844 });
  const history = ["old", "one", "two", "live"].map(id => ({ id, name: id, visibility: "visible", source: { kind: "remote", path: "/runs/" + id } }));
  const requests: any[] = [];
  await page.addInitScript(() => {
    localStorage.setItem("analysis.ids", JSON.stringify(["old"]));
    localStorage.setItem("monitor.comparisons", JSON.stringify(["old"]));
  });
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    let body: any = [];
    if (path === "/api/settings/local") body = { configured: true };
    if (path === "/api/connection") body = { connected: true };
    if (path === "/api/history") body = history;
    if (path === "/api/runs") body = [{ id: "live", display_name: "live", status: "running", remote_path: "/runs/live" }];
    if (path === "/api/queue") body = { runs: [], paused: false };
    if (path === "/api/analysis/series") { requests.push(route.request().postDataJSON()); body = { series: [], metrics: ["val_ppl"], warnings: [] }; }
    await route.fulfill({ json: body });
  });
  await page.goto("/");
  await page.locator("nav").getByRole("button", { name: "历史管理", exact: true }).click();
  await page.getByRole("checkbox", { name: "选择 one", exact: true }).check();
  await page.getByRole("checkbox", { name: "选择 two", exact: true }).check();
  await page.locator("main").getByRole("button", { name: "画图与列表", exact: true }).click();
  await expect.poll(() => requests.some(r => !r.live_ids && JSON.stringify(r.history_ids) === '["one","two"]')).toBe(true);
  await page.locator(".history-picker summary").click();
  await expect(page.locator(".history-picker label").filter({ hasText: "old" }).getByRole("checkbox")).not.toBeChecked();
  await expect(page.locator(".history-picker label").filter({ hasText: "one" }).getByRole("checkbox")).toBeChecked();
  await page.locator("nav").getByRole("button", { name: "历史管理", exact: true }).click();
  await page.getByRole("checkbox", { name: "选择 two", exact: true }).check();
  await page.getByRole("checkbox", { name: "选择 live", exact: true }).check();
  await page.locator("main").getByRole("button", { name: "运行监控", exact: true }).click();
  await expect(page.getByText("历史对照（1）", { exact: true })).toBeVisible();
  await expect.poll(() => requests.some(r => r.live_ids?.includes("live") && r.history_ids.includes("two") && !r.history_ids.includes("old") && !r.history_ids.includes("one"))).toBe(true);
  await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem("monitor.comparisons") || "[]"))).toEqual(["two"]);
});
}

test("monitor runs follow start time while queued runs follow queue priority", async ({ page }) => {
  const runs = [
    { id: "old", status: "completed", created_at: 1 },
    { id: "new-run", status: "running", attempt_started_at: 300, created_at: 2 },
    { id: "q1", status: "queued", created_at: 50 },
    { id: "old-run", status: "running", attempt_started_at: 100, created_at: 99 },
    { id: "q2", status: "queued", created_at: 10 },
    { id: "recent", status: "stopped", created_at: 100 },
  ].map(r => ({ ...r, display_name: r.id }));
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    const body = path === "/api/settings/local" ? { configured: true }
      : path === "/api/runs" ? runs : path === "/api/queue" ? { runs: [runs[4], runs[2]], paused: false }
      : path === "/api/analysis/series" ? { series: [], warnings: [] } : [];
    await route.fulfill({ json: body });
  });
  await page.goto("/");
  await expect(page.locator(".run-row strong")).toHaveText(["new-run", "old-run", "q2", "q1", "recent", "old"]);
});
