import { expect, test } from "@playwright/test";

test("keeps the shared Matrix open across reloads and offline machine switches", async ({ page }) => {
  const selectedMachineRequests: string[] = [];
  const matrixRequests: string[] = [];
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.startsWith("/api/machines/unreachable/")) {
      selectedMachineRequests.push(path);
      return route.fulfill({ status: 502, json: { detail: "机器离线" } });
    }
    if (path === "/api/matrix") {
      matrixRequests.push(path);
      return route.fulfill({ json: {
        version: 1, tasks: [{ id:"t", label:"本地基准", orders:["order1"] }],
        models: [{id:"m", label:"本地模型"}], scales:["r8"],
        defaults:[{task:"t", model:"m", scale:"r8", param:"base", lr:.001, preferred:true, selection:"manual"}],
        records:[{task:"t", model:"m", scale:"r8", param:"base", lr:.001,
          split:"dev", seed:42, order:"order1", metrics:{AA:73.25}, source:"cached local run"}],
      } });
    }
    const data = path === "/api/machines" ? {current:"local",names:["local","unreachable"]}
      : path === "/api/settings/local" ? {configured:true}
      : path === "/api/connection" ? {connected:true}
      : path === "/api/workspace-sync" ? {mode:"off",state:"idle"}
      : path === "/api/fleet" ? {machines:[]} : [];
    return route.fulfill({json:data});
  });
  await page.goto("/?monitor&machine=unreachable");
  await page.getByRole("button", {name:"Matrix", exact:true}).click();
  const table = page.getByRole("table", {name:"实验结果矩阵"});
  await expect(table.getByRole("columnheader", {name:"本地基准"})).toBeVisible();
  await page.reload();
  await expect(table.getByRole("cell").getByText("73.25", {exact:true}).first()).toBeVisible();
  await page.getByLabel("当前机器").selectOption("local");
  await expect(table.getByRole("cell").getByText("73.25", {exact:true}).first()).toBeVisible();
  await page.getByLabel("当前机器").selectOption("unreachable");
  await expect(table.getByRole("cell").getByText("73.25", {exact:true}).first()).toBeVisible();
  await expect(page.getByRole("button", {name:"Matrix", exact:true})).toHaveAttribute("aria-current", "page");
  expect(matrixRequests.length).toBeGreaterThanOrEqual(4);
  expect(selectedMachineRequests.some(path => path.endsWith("/api/connection"))).toBe(true);
  expect(selectedMachineRequests.some(path => path.includes("/api/matrix"))).toBe(false);
});
