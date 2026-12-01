import { expect, test } from "@playwright/test";

test("restore missing baseline differences beside their metric and persist the template", async ({ page }) => {
  let template = { id: "default", name: "默认模板", columns: [
    { id: "name", kind: "name", title: "实验" },
    { id: "best", kind: "metric", field: "val_ppl", aggregate: "min", title: "最佳 PPL" },
    { id: "final", kind: "metric", field: "val_ppl", aggregate: "final", title: "最终 PPL" },
  ] as any[] };
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    let body: any = [];
    if (path === "/api/settings/local") body = { configured: true };
    if (path === "/api/connection") body = { connected: true };
    if (path === "/api/queue") body = { runs: [], paused: false, revision: 0 };
    if (path === "/api/analysis/series") body = { series: [], metrics: ["val_ppl"], warnings: [] };
    if (path === "/api/templates") body = [template];
    if (path === "/api/templates/default") {
      template = { ...template, ...route.request().postDataJSON() };
      body = template;
    }
    if (path === "/api/analysis/table") body = { headers: route.request().postDataJSON().columns.map((c: any) => c.title), rows: [], warnings: [] };
    await route.fulfill({ json: body });
  });
  async function openEditor() {
    await page.goto("/");
    await page.getByRole("button", { name: "画图与列表", exact: true }).click();
    await page.getByRole("tab", { name: "列表", exact: true }).click();
    await page.getByRole("button", { name: "编辑列与模板" }).click();
  }
  await openEditor();
  await page.getByLabel("差值对应指标列").selectOption("final");
  await page.getByRole("button", { name: "△ vs baseline", exact: true }).click();
  await expect.poll(() => template.columns.map((c) => c.kind)).toEqual(["name", "metric", "metric", "metric_delta"]);
  expect(template.columns[3].parent_id).toBe("final");
  await page.getByRole("button", { name: "△ vs baseline", exact: true }).click();
  await expect.poll(() => template.columns.map((c) => c.kind)).toEqual(["name", "metric", "metric_delta", "metric", "metric_delta"]);
  expect(template.columns[2].parent_id).toBe("best");
  await expect(page.getByRole("button", { name: "△ vs baseline", exact: true })).toBeDisabled();
  await openEditor();
  await expect(page.getByRole("columnheader", { name: "△ vs baseline", exact: true })).toHaveCount(2);
  await expect(page.getByRole("button", { name: "△ vs baseline", exact: true })).toBeDisabled();
});
