import { expect, test } from "@playwright/test";

test("monitor and history plots render each state-update metric", async ({ page }) => {
  const names = ["backbone_update_rms", "ca_update_rms", "total_update_rms", "backbone_total_cosine", "backbone_ca_cosine", "ca_total_cosine"];
  const requests: string[] = [];
  await page.addInitScript(() => localStorage.setItem("analysis.ids", '["run"]'));
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    let body: any = [];
    if (path === "/api/settings/local") body = { configured: true };
    if (path === "/api/connection") body = { connected: true };
    if (path === "/api/queue") body = { runs: [], revision: 0, paused: false };
    if (path === "/api/runs") body = [{ id: "run", status: "running", display_name: "测试实验" }];
    if (path === "/api/history") body = [{ id: "run", name: "测试实验", visibility: "visible", parameters: {} }];
    if (path === "/api/analysis/series") {
      const {metric, x_axis: axis} = route.request().postDataJSON();
      requests.push(metric);
      body = { metrics: ["val_ppl", "update_rms", ...names], axes: ["tokens"], warnings: [],
        series: [{ id: "run", name: "测试实验", points: axis === "layer_tick" ? [{ x: 1, y: -.2, label: "L1T1" }, { x: 1001, y: -.1, label: "L2T1" }] : [{ x: 1e6, y: .02 }, { x: 2e6, y: .01 }] }] };
    }
    await route.fulfill({ json: body });
  });
  await page.goto("/");
  for (const metric of names) {
    await page.getByLabel("指标", { exact: true }).selectOption(metric);
    await expect(page.getByRole("img", { name: `${metric} 实验曲线` })).toBeVisible();
  }
  const monitorAxis = page.getByLabel("运行监控横轴");
  await expect(monitorAxis.locator("option")).toHaveText(["训练 tokens", "L", "L&T"]);
  await monitorAxis.selectOption("layer_tick");
  await expect(page.locator(".warning")).toHaveCount(0);
  await page.getByRole("button", { name: "画图与列表", exact: true }).click();
  for (const metric of names) {
    await page.getByLabel("指标", { exact: true }).selectOption(metric);
    await expect(page.getByRole("img", { name: `${metric} 实验曲线` })).toBeVisible();
  }
  const axis = page.getByLabel("横轴", { exact: true });
  await expect(axis.locator("option")).toHaveText(["训练 tokens", "L", "L&T"]);
  await axis.selectOption("layer");
  await expect(axis).toHaveValue("layer");
  await axis.selectOption("layer_tick");
  await expect(axis).toHaveValue("layer_tick");
  for (const metric of names) expect(requests.filter((m) => m === metric).length).toBeGreaterThanOrEqual(2);
});

test("live experiments are excluded from history comparisons and return after completion", async ({ page }) => {
  let status = "running";
  const requests: any[] = [];
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    let body: any = [];
    if (path === "/api/settings/local") body = { configured: true };
    if (path === "/api/connection") body = { connected: true };
    if (path === "/api/queue") body = { runs: [], paused: false };
    if (path === "/api/runs") body = [{ id: "live", status, display_name: "正在训练", remote_path: "/runs/live", ssh_alias: "gpu" }];
    if (path === "/api/history") body = [
      { id: "live", name: "自动历史", visibility: "visible" },
      { id: "imported", name: "同目录导入", visibility: "visible", source: { kind: "remote", path: "/runs/live/", ssh_alias: "gpu" } },
      { id: "done", name: "已完成对照", visibility: "visible" },
    ];
    if (path === "/api/analysis/series") {
      requests.push(route.request().postDataJSON());
      body = { metrics: ["val_ppl"], axes: ["tokens"], series: [], warnings: [] };
    }
    await route.fulfill({ json: body });
  });
  await page.goto("/");
  const picker = page.locator("details").filter({ has: page.locator("summary", { hasText: "历史对照" }) });
  await picker.locator("summary").click();
  await expect(picker.getByRole("checkbox")).toHaveCount(1);
  await expect(picker).not.toContainText("自动历史");
  await expect(picker).not.toContainText("同目录导入");
  await picker.getByRole("button", { name: "全选", exact: true }).click();
  await expect.poll(() => requests.at(-1)?.history_ids).toEqual(["live", "done"]);
  status = "completed";
  await expect(picker.getByRole("checkbox")).toHaveCount(3, { timeout: 10000 });
  await expect(picker.getByRole("checkbox", { name: "自动历史" })).not.toBeChecked();
  status = "running";
  await expect(picker.getByRole("checkbox")).toHaveCount(1, { timeout: 10000 });
});
