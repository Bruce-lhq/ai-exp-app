import { test, expect, type Page } from "@playwright/test";
import type { Catalog } from "../src/features/matrix/projection";

const tasks = ["TRACE", "Long-15", "SuperNI", "QA"].map(id => ({ id, label: id, orders: ["primary", "reverse"] }));
const models = ["SeqLoRA", "IncLoRA"].map(id => ({ id, label: id }));
function fixture(): Catalog {
  const records: Catalog["records"] = [];
  const defaults: Catalog["defaults"] = [];
  for (const { id: task } of tasks) {
    for (const { id: model } of models) {
      const param = model === "SeqLoRA" ? "base" : "preset";
      const lr = model === "SeqLoRA" ? 0.001 : 0.0003;
      defaults.push({ task, model, param, scale: "r8", lr, preferred: true });
      const base = { task, model, order: "primary", param, scale: "r8", lr };
      records.push({ ...base, split: "dev", seed: 42, metrics: { AA: model === "SeqLoRA" ? 74 : 80 }, source: task + "/" + model + "/dev" });
      records.push({ ...base, split: "test", seed: 42, metrics: { AA: 72, BWT: -3 }, source: task + "/" + model + "/test42" });
      if (model === "SeqLoRA") {
        records.push({ ...base, split: "test", seed: 43, metrics: { AA: 76, BWT: -1 }, source: task + "/" + model + "/test43" });
        records.push({ ...base, split: "dev", seed: 42, lr: 0.002, metrics: { AA: 99 }, source: task + "/second-lr" });
      }
    }
  }
  return { version: 1, tasks, models, scales: ["r8", "r138"], defaults, records };
}

async function open(page: Page, catalog: Catalog, query = "") {
  const requested: string[] = [];
  await page.route("**/api/**", route => {
    const url = new URL(route.request().url()).pathname;
    const path = url.replace(/^\/api\/machines\/[^/]+\/api\//, "/api/");
    requested.push(url);
    const body = path === "/api/matrix" ? catalog
      : path === "/api/machines" ? { current: "first", names: ["first", "second"] }
      : path === "/api/fleet" ? { machines: [] }
      : path === "/api/settings/local" ? { configured: true }
      : path === "/api/connection" ? { connected: true }
      : path === "/api/workspace-sync" ? { mode: "off", state: "idle" } : [];
    return route.fulfill({ json: body });
  });
  await page.goto("/" + query);
  await page.getByRole("button", { name: "Matrix", exact: true }).click();
  await expect(page.getByRole("button", { name: "Matrix", exact: true })).toHaveAttribute("aria-current", "page");
  return requested;
}

test("pivots default-LR scores, ranks with missing seeds, and exposes cell evidence", async ({ page }, info) => {
  const requests = await open(page, fixture(), "?machine=second");
  const table = page.getByRole("table", { name: "实验结果矩阵" });
  await expect(table.getByRole("columnheader")).toHaveCount(6);
  expect(requests).toContain("/api/matrix");
  expect(requests).not.toContain("/api/machines/second/api/matrix");
  await page.getByRole("button", { name: "调参 dev" }).click();
  await expect(page.getByLabel("任务", { exact: true })).toBeDisabled();
  await expect(table.getByRole("rowheader")).toHaveText(["IncLoRA", "SeqLoRA"]);
  await page.getByRole("button", { name: "切换为升序" }).click();
  await expect(table.getByRole("rowheader")).toHaveText(["SeqLoRA", "IncLoRA"]);
  const seq = table.getByRole("row").filter({ has: page.getByRole("rowheader", { name: "SeqLoRA" }) });
  await expect(seq.getByRole("cell").first()).toHaveText("74.00");
  await seq.getByRole("button").first().click();
  await expect(page.getByRole("dialog")).toContainText("TRACE/SeqLoRA/dev");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.getByRole("button", { name: "测试 test" }).click();
  await page.getByLabel("Seed", { exact: true }).selectOption("avg");
  await expect(seq.getByRole("cell").first()).toHaveText("74.00 ± 2.83");
  await expect(table.getByRole("rowheader")).toHaveText(["SeqLoRA", "IncLoRA"]);
  const inc = table.getByRole("row").filter({ has: page.getByRole("rowheader", { name: "IncLoRA" }) });
  await expect(inc.getByRole("cell").first()).toHaveText("NOT RUN");
  await page.screenshot({ path: info.outputPath("matrix-seed-avg.png"), fullPage: true });
  await page.getByLabel("横轴").selectOption("seed");
  await expect(table.getByRole("columnheader")).toHaveText(["模型", "42", "43", "44", "Avg"]);
  await page.getByLabel("横轴").selectOption("order");
  await page.getByLabel("任务", { exact: true }).selectOption("TRACE");
  await expect(table.getByRole("columnheader")).toHaveText(["模型", "primary", "reverse", "Avg"]);
  await page.getByLabel("横轴").selectOption("metric");
  await expect(table.getByRole("columnheader")).toHaveText(["模型", "AA", "BWT", "FT", "AFR"]);
  await page.getByRole("button", { name: "调参 dev" }).click();
  await expect(table.getByRole("columnheader")).toHaveText(["模型", "AA"]);
});

test("shows row-local LR trials and model-specific parameter rows on mobile", async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const catalog = fixture();
  catalog.records = catalog.records.filter(record => record.task !== "TRACE");
  await open(page, catalog);
  await page.getByRole("button", { name: "调参 dev" }).click();
  await page.getByLabel("横轴").selectOption("lr");
  await expect(page.getByLabel("任务", { exact: true })).toHaveValue("Long-15");
  const table = page.getByRole("table");
  await expect(table.getByRole("columnheader")).toHaveText(["模型", "学习率 / AA"]);
  const rows = table.getByRole("row");
  await expect(rows.filter({ has: page.getByRole("rowheader", { name: "SeqLoRA" }) }).locator("button.matrix-score")).toHaveCount(2);
  await expect(rows.filter({ has: page.getByRole("rowheader", { name: "IncLoRA" }) }).locator("button.matrix-score")).toHaveCount(1);
  await page.getByLabel("纵轴").selectOption("param");
  await page.getByLabel("模型族").selectOption("SeqLoRA");
  await expect(table.getByRole("rowheader")).toHaveCount(1);
  await expect(table.getByText("99.00")).toBeVisible();
  await page.screenshot({ path: info.outputPath("matrix-lr-mobile.png"), fullPage: true });
  await page.setViewportSize({ width: 320, height: 720 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("shows missing and active states, and refreshes an open cell without losing its selection", async ({ page }) => {
  await page.clock.install();
  const catalog = fixture();
  catalog.records = [];
  catalog.defaults = [];
  catalog.unavailable = [{ task: "Long-15", model: "SeqLoRA", scale: "r8", reason: "该参数量不适用" }];
  const activity = {
    task: "TRACE", model: "SeqLoRA", param: "base", scale: "r8", order: "primary", seed: 42,
    split: "dev" as const, lr: 0.001, machine: "a100", run_id: "run-without-score",
    slot: "current" as const, checked_at: Date.now() / 1000, status: "queued" as const,
  };
  catalog.activity = [activity];
  await open(page, catalog);
  const table = page.getByRole("table", { name: "实验结果矩阵" });
  const seq = table.getByRole("row").filter({ has: page.getByRole("rowheader", { name: "SeqLoRA" }) });
  const cell = seq.getByRole("cell").first();
  await expect(cell).toHaveText("A100 QUEUED · 1e-3");
  await expect(seq.getByRole("cell").nth(1)).toHaveText("N/A");
  await cell.getByRole("button").click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("A100 QUEUED");
  await expect(dialog.getByRole("button", { name: "关闭分数详情" })).toBeFocused();
  catalog.activity = [{ ...activity, status: "running", checked_at: Date.now() / 1000 + 20 }];
  await page.clock.fastForward(20_500);
  await expect(dialog).toContainText("A100 RUNNING");
  await expect(dialog.getByRole("button", { name: "关闭分数详情" })).toBeFocused();
  catalog.activity = [{ ...activity, status: "running", checked_at: activity.checked_at, stale: true }];
  await page.clock.fastForward(20_500);
  await expect(dialog).toContainText("上次确认状态");
  await page.route("**/api/matrix", route => route.fulfill({ status: 503, json: { detail: "暂时离线" } }), { times: 1 });
  await page.clock.fastForward(20_500);
  await expect(page.getByRole("alert")).toContainText("当前显示上次读取的结果");
  await expect(dialog).toContainText("A100 RUNNING");
  await page.keyboard.press("Escape");
  await expect(cell).toHaveText("A100 RUNNING · 1e-3");
  await page.getByLabel("横轴").selectOption("lr");
  await expect(seq).toContainText("A100 RUNNING");
  await expect(seq).toContainText("1e-3");
  await page.getByLabel("模型族").selectOption("IncLoRA");
  const never = table.getByRole("button", { name: /NOT RUN/ });
  await expect(never).toHaveCount(1);
  await never.click();
  await expect(dialog).toContainText("NOT RUN");
});

const recipe = { task: "TRACE", model: "SeqLoRA", scale: "r8", param: "base", split: "dev", orders: ["primary"], seeds: [42] };
function mockTargets(page: Page, rows = [recipe]) {
  return page.route("**/api/matrix/targets?**", route => route.fulfill({ json: { targets: [
    { machine: "a100", available: true, rows }, { machine: "h100", available: false, rows: [], reason: "此设备未登记配方" },
  ] } }));
}

test("submits a concrete LR in the background, deduplicates and retains receipts across navigation", async ({ page }) => {
  await open(page, fixture(), "?machine=second");
  await mockTargets(page);
  const bodies: { request_id: string; [name: string]: unknown }[] = [];
  let resume!: () => void;
  const gate = new Promise<void>(resolve => { resume = resolve; });
  await page.route("**/api/matrix/trials", async route => {
    const body = route.request().postDataJSON();
    bodies.push(body);
    await gate;
    await route.fulfill({ json: { request_id: body.request_id, status: "queued" } });
  });
  await page.route("**/api/matrix/trials/*", route => route.fulfill({ json: { request_id: bodies[0].request_id, status: "submitted", run_id: "mock-run" } }));
  await page.getByLabel("横轴").selectOption("lr");
  const add = page.getByRole("button", { name: "为 SeqLoRA 添加学习率实验" });
  const field = page.getByLabel("自定义学习率");
  const submit = page.getByRole("button", { name: "加入队列", exact: true });
  await add.click();
  await expect(page.getByRole("radio", { name: "h100" })).toBeDisabled();
  await expect(page.getByRole("dialog")).toContainText("此设备未登记配方");
  await field.fill("Infinity");
  await expect(submit).toBeDisabled();
  await field.fill("0");
  await expect(submit).toBeDisabled();
  await field.fill("3e-4");
  await submit.click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect.poll(() => bodies.length).toBe(1);
  expect(bodies[0]).toMatchObject({ task: "TRACE", machine: "a100", lr: 0.0003, model: "SeqLoRA", scale: "r8", split: "dev", seed: 42, order: "primary", param: "base" });
  await add.click();
  await field.fill("0.0003");
  await submit.click();
  await expect(page.getByText("此实验已有提交记录，已沿用原请求。")).toBeVisible();
  expect(bodies).toHaveLength(1);
  await page.getByRole("button", { name: "首页", exact: true }).click();
  await page.getByLabel("实验提交状态").locator("summary").click();
  await expect(page.getByLabel("实验提交状态")).toContainText("SeqLoRA");
  await expect(page.getByLabel("实验提交状态")).not.toContainText(bodies[0].request_id);
  resume();
  await expect(page.getByLabel("实验提交状态")).toHaveCount(0, { timeout: 10_000 });
  await page.goto("/?machine=first&matrix=1");
  await expect(page.getByLabel("实验提交状态")).toHaveCount(0);
});

test("requires a concrete aggregate recipe and retries an uncertain receipt with its original ID", async ({ page }) => {
  await open(page, fixture());
  await mockTargets(page, [recipe, { ...recipe, param: "alternate" }]);
  const ids: string[] = [];
  await page.route("**/api/matrix/trials", async route => {
    const id = route.request().postDataJSON().request_id;
    ids.push(id);
    await route.fulfill({ json: { request_id: id, status: ids.length === 1 ? "unknown" : "submitted", error: ids.length === 1 ? "等待设备回执" : undefined } });
  });
  await page.getByLabel("横轴").selectOption("lr");
  await page.getByLabel("任务", { exact: true }).selectOption("avg");
  await page.getByLabel("顺序", { exact: true }).selectOption("avg");
  await page.getByRole("button", { name: "为 SeqLoRA 添加学习率实验" }).click();
  await page.getByLabel("自定义学习率").fill("1e-4");
  const submit = page.getByRole("button", { name: "加入队列", exact: true });
  await expect(submit).toBeDisabled();
  await page.getByLabel("实验任务").selectOption("TRACE");
  await page.getByLabel("实验顺序").selectOption("primary");
  await expect(page.getByLabel("实验参数配置")).toHaveValue("");
  await page.getByLabel("实验参数配置").selectOption("alternate");
  await submit.click();
  const panel = page.getByLabel("实验提交状态");
  await panel.locator("summary").click();
  await expect(panel).toContainText("等待设备回执");
  await panel.getByRole("button", { name: "重试原请求" }).click();
  await expect(panel).toHaveCount(0);
  expect(ids).toHaveLength(2);
  expect(ids[0]).toBe(ids[1]);
});

test("accepts only a locked test rate and reports the local queue's rejection", async ({ page }) => {
  await open(page, fixture());
  await page.route("**/api/matrix/targets?**", route => route.fulfill({ json: { targets: [
    { machine: "a100", available: true, rows: [{ ...recipe, split: "test", lr: .001 }] },
  ] } }));
  await page.route("**/api/matrix/trials", route => route.fulfill({ status: 422, json: { detail: "配方已更改，请刷新目标列表" } }));
  await page.getByRole("button", { name: "测试 test" }).click();
  await page.getByLabel("横轴").selectOption("lr");
  await page.getByRole("button", { name: "为 SeqLoRA 添加学习率实验" }).click();
  await page.getByLabel("自定义学习率").fill("1e-5");
  const submit = page.getByRole("button", { name: "加入队列", exact: true });
  await expect(submit).toBeDisabled();
  await expect(page.getByRole("dialog")).toContainText("已锁定学习率 0.001");
  await page.getByLabel("自定义学习率").fill("1e-3");
  await submit.click();
  const panel = page.getByLabel("实验提交状态");
  await panel.locator("summary").click();
  await expect(panel).toContainText("提交失败 · 配方已更改");
  await expect(panel).toContainText("a100");
});

test("ties each active rate to its own task, machine and slot on default, aggregate and LR axes", async ({ page }) => {
  const c = fixture();
  const base = { ...c.records[0], run_id: "sweep", machine: "a100" };
  c.activity = [
    { ...base, lr: .0001, status: "running", slot: "current", lane: "2", position: 0 },
    { ...base, lr: .0003, status: "queued", slot: "waiting", lane: "2", position: 1 },
    { ...base, lr: undefined, task: "QA", machine: "rtx3090", run_id: "unresolved", status: "running" },
  ];
  await open(page, c);
  const row = page.getByRole("row").filter({ has: page.getByRole("rowheader", {name: "SeqLoRA"}) });
  const cells = row.getByRole("cell");
  await expect(cells.first()).toHaveText("74.00A100 RUNNING · 1e-4 +1");
  await expect(cells.nth(3)).toContainText("RTX3090 RUNNING · LR 待确认");
  await expect(cells.nth(4)).toContainText("74.00A100 RUNNING · 1e-4 +2");
  await cells.last().getByRole("button").click();
  const list = page.getByRole("dialog").locator(".matrix-activity-list li");
  await expect(list).toHaveCount(3);
  await expect(list.filter({ hasText: "A100 RUNNING" })).toContainText("LR 0.0001");
  await expect(list.filter({ hasText: "A100 QUEUED" })).toContainText("LR 0.0003");
  await expect(list.filter({ hasText: "A100 QUEUED" })).toContainText("等待任务 · 通道 2 · 位置 1");
  await expect(list.filter({ hasText: "RTX3090 RUNNING" })).toContainText("QA");
  await page.keyboard.press("Escape");
  await page.getByLabel("横轴").selectOption("lr");
  const running = row.locator("button.matrix-score").filter({ hasText: "A100 RUNNING" });
  await expect(running).toHaveText("1e-4A100 RUNNING");
  await expect(row.locator("button.matrix-score").filter({ hasText: "A100 QUEUED" })).toHaveText("3e-4A100 QUEUED");
});

test("stars a real rate, changes the default matrix across reloads, and restores the verified choice", async ({ page }) => {
  const c = fixture();
  const recipe = c.defaults.find(d => d.task === "TRACE" && d.model === "SeqLoRA")!;
  Object.assign(recipe, {selection: "locked", source: "verified-lock.json", candidate_lrs: [.001, .002]});
  const locked = { ...recipe };
  const mutations: string[] = [];
  await open(page, c);
  await page.route("**/api/matrix/stars", async route => {
    const body = route.request().postDataJSON();
    expect(body).toMatchObject({ task: "TRACE", model: "SeqLoRA", scale: "r8", param: "base" });
    const method = route.request().method();
    mutations.push(method);
    c.stars = method === "PUT" ? [body] : [];
    Object.assign(recipe, method === "PUT" ? { ...body, selection: "manual" } : locked);
    await route.fulfill({ json: { ok: true } });
  });
  const axis = page.getByLabel("横轴");
  const star = (lr: string, pressed: boolean) => page.getByRole("button", { name: "SeqLoRA · " + lr + " · " + (pressed ? "取消手选" : "手选为最优学习率") });
  await axis.selectOption("lr");
  await expect(page.getByRole("rowheader").filter({hasText:"SeqLoRA"})).toContainText("已锁定");
  await star("2e-3", false).click();
  await expect(star("2e-3", true)).toHaveAttribute("aria-pressed", "true");
  await axis.selectOption("task");
  const row = page.getByRole("row").filter({ has: page.getByRole("rowheader", {name:"SeqLoRA"}) });
  await expect(row.getByRole("cell").first()).toHaveText("99.00");
  await row.getByRole("cell").first().getByRole("button").click();
  await expect(page.getByRole("dialog")).toContainText("手选用于默认展示");
  await page.keyboard.press("Escape");
  await page.goto("/?matrix");
  await expect(row.getByRole("cell").first()).toHaveText("99.00");
  await axis.selectOption("lr");
  await star("1e-3", false).click();
  await expect(star("1e-3", true)).toHaveAttribute("aria-pressed","true");
  await expect(star("2e-3", false)).toHaveAttribute("aria-pressed","false");
  await star("1e-3", true).click();
  await expect(page.getByRole("rowheader").filter({hasText:"SeqLoRA"})).toContainText("已锁定");
  await page.getByLabel("任务", {exact:true}).selectOption("avg");
  await expect(star("1e-3", false)).toBeDisabled();
  await axis.selectOption("task");
  await expect(row.getByRole("cell").first()).toHaveText("74.00");
  expect(mutations).toEqual(["PUT", "PUT", "DELETE"]);
});

test("permits a registered dev candidate before scoring and guards test-only rates", async ({ page }) => {
  const c = fixture();
  const run = {...c.records[0], lr:.003, machine:"a100",run_id:"candidate",status:"queued" as const};
  c.activity=[run];
  c.records.push({...c.records[0],split:"test",lr:.004});
  await open(page, c);
  await page.route("**/api/matrix/stars", async route => {
    c.stars=[route.request().postDataJSON()];
    Object.assign(c.defaults[0],c.stars[0],{selection:"manual"});
    await route.fulfill({json:{ok:true}});
  });
  await page.getByLabel("横轴").selectOption("lr");
  await page.getByRole("button",{name:"SeqLoRA · 3e-3 · 手选为最优学习率"}).click();
  await expect(page.getByRole("button",{name:"SeqLoRA · 3e-3 · 取消手选"})).toHaveAttribute("aria-pressed","true");
  await expect(page.getByText(/已手选.*尚无 dev AA 分数/)).toBeVisible();
  await page.getByRole("button",{name:"测试 test"}).click();
  await expect(page.getByRole("button",{name:"SeqLoRA · 4e-3 · 手选为最优学习率"})).toBeDisabled();
});

test("preempts an in-flight matrix fetch when a new trial is acknowledged", async ({ page }) => {
  const c = fixture();
  await open(page, c);
  await mockTargets(page);
  await page.getByLabel("横轴").selectOption("lr");
  let reads = 0;
  let endRead!: () => void;
  const gate = new Promise<void>(resolve => { endRead=resolve; });
  await page.route("**/api/matrix", async route => {
    reads++;
    if (reads === 1) await gate;
    await route.fulfill({json:c}).catch(()=>{});
  });
  await page.route("**/api/matrix/trials", async route => {
    const body=route.request().postDataJSON();
    c.activity=[{...body, run_id:body.request_id, status:"queued"}];
    await route.fulfill({json:{request_id:body.request_id,status:"submitted",run_id:body.request_id}});
  });
  await page.getByRole("button",{name:"刷新",exact:true}).click();
  await expect.poll(()=>reads).toBe(1);
  await page.getByRole("button",{name:"为 SeqLoRA 添加学习率实验"}).click();
  await page.getByLabel("自定义学习率").fill("5e-3");
  await page.getByRole("button",{name:"加入队列",exact:true}).click();
  await expect(page.getByRole("button",{ name:/SeqLoRA · lr 5e-3，A100 QUEUED/ })).toBeVisible({timeout:3000});
  endRead();
  expect(reads).toBeGreaterThan(1);
});

async function storedCount(page: Page) {
  return page.evaluate(() => new Promise<number>((resolve,reject) => {
    const o = indexedDB.open("ai-experiment.matrix", 1);
    o.onsuccess = () => {
      const db = o.result;
      if (!db.objectStoreNames.contains("snapshots")) { db.close(); resolve(-1); return; }
      const r = db.transaction("snapshots").objectStore("snapshots").get("/api/matrix");
      r.onsuccess = () => { resolve(r.result?.catalog?.records?.length ?? -1); db.close(); };
      r.onerror = () => { reject(r.error); db.close(); };
    };
    o.onerror = () => reject(o.error);
  }));
}

test("opens IndexedDB results on another machine before a hung fetch, retains filters through failure, and persists a real clear", async ({ page }) => {
  const c=fixture();
  await open(page,c);
  await expect.poll(()=>storedCount(page)).toBe(c.records.length);
  let release!:()=>void;
  const gate=new Promise<void>(r=>{release=r;});
  await page.route("**/api/matrix/cache",route=>route.abort());
  await page.route("**/api/matrix",async route=>{
    await gate;
    await route.fulfill({status:503,json:{detail:"工作台读取暂不可用"}});
  });
  await page.goto("/?machine=second&matrix");
  const row=page.getByRole("row").filter({has:page.getByRole("rowheader",{name:"SeqLoRA"})});
  await expect(row.getByRole("cell").first()).toHaveText("74.00");
  await expect(page.getByText("本地缓存 · 上次更新")).toBeVisible();
  await page.getByLabel("横轴").selectOption("lr");
  await row.locator(".matrix-score").first().click();
  await expect(page.getByRole("dialog")).toContainText("TRACE/SeqLoRA/dev");
  release();
  await expect(page.getByRole("alert")).toContainText("当前显示上次读取的结果");
  await expect(page.getByRole("dialog")).toContainText("74.00");
  await page.keyboard.press("Escape");
  await expect(page.getByLabel("横轴")).toHaveValue("lr");
  await page.route("**/api/matrix",route=>route.fulfill({json:{version:1,tasks:[],models:[],scales:[],defaults:[],records:[]}}));
  await page.getByRole("button",{name:"刷新",exact:true}).click();
  await expect(page.getByRole("heading",{name:"暂无结果目录"})).toBeVisible();
  await expect.poll(()=>storedCount(page)).toBe(0);
  await page.route("**/api/matrix",route=>route.abort());
  await page.reload();
  await expect(page.getByRole("heading",{name:"暂无结果目录"})).toBeVisible();
  await expect(page.getByRole("table",{name:"实验结果矩阵"})).toHaveCount(0);
});

test("ignores delayed older IndexedDB and local service snapshots after a fresh response", async ({ page }) => {
  const old=fixture();
  await open(page,old);
  await expect.poll(()=>storedCount(page)).toBe(old.records.length);
  await page.addInitScript(() => {
    const original=IDBObjectStore.prototype.get;
    IDBObjectStore.prototype.get=function(key){
      const r=original.call(this,key);
      if(this.name==="snapshots" && this.transaction.mode==="readonly") {
        r.addEventListener("success",e=>{
          e.stopImmediatePropagation();
          (window as any).releaseMatrixRead=()=>r.dispatchEvent(new Event("success"));
        },{once:true});
      }
      return r;
    };
  });
  let unblock!:()=>void, cache!:()=>void;
  const a=new Promise<void>(r=>{unblock=r;}), b=new Promise<void>(r=>{cache=r;});
  const fresh=fixture();
  fresh.records[0].metrics.AA=97;
  await page.route("**/api/matrix",async r=>{await a; await r.fulfill({json:fresh});});
  await page.route("**/api/matrix/cache",async r=>{await b; await r.fulfill({json:{catalog:old,saved_at:1_700_000_000}});});
  await page.goto("/?matrix");
  await page.waitForFunction(()=>!!(window as any).releaseMatrixRead);
  unblock();
  const row=page.getByRole("row").filter({has:page.getByRole("rowheader",{name:"SeqLoRA"})});
  await expect(row.getByRole("cell").first()).toHaveText("97.00");
  await page.evaluate(()=>(window as any).releaseMatrixRead());
  cache();
  await expect(row.getByRole("cell").first()).toHaveText("97.00");
  await expect(page.getByText("本地缓存 · 上次更新")).toHaveCount(0);
});

test("restores the backend's last complete snapshot on first use and keeps its real timestamp",async({page})=>{
  const c=fixture();
  await open(page,{...c,records:[]});
  await expect.poll(()=>storedCount(page)).toBe(0);
  // A new origin-local database can have no usable catalog; the service cache still restores it.
  await page.route("**/api/matrix",r=>r.fulfill({json:{...c,cache_info:{saved_at:1_700_000_000,stale:true}}}));
  await page.route("**/api/matrix/cache",r=>r.fulfill({json:{catalog:c,saved_at:1_700_000_000}}));
  await page.evaluate(()=>new Promise<void>((resolve,reject)=>{
    const r=indexedDB.deleteDatabase("ai-experiment.matrix");r.onsuccess=()=>resolve();r.onerror=()=>reject(r.error);
  }));
  await page.goto("/?matrix");
  await expect(page.locator(".matrix-cache-note time")).toHaveAttribute("datetime","2023-11-14T22:13:20.000Z");
  await expect(page.getByRole("table")).toBeVisible();
});

test("rejects corrupt cache data and still renders fresh results without IndexedDB access", async ({page})=>{
  const c=fixture();
  await open(page,c);
  await expect.poll(()=>storedCount(page)).toBe(c.records.length);
  await page.evaluate(()=>new Promise<void>((resolve,reject)=>{
    const o=indexedDB.open("ai-experiment.matrix",1);
    o.onsuccess=()=>{
      const db=o.result, tx=db.transaction("snapshots","readwrite");
      tx.objectStore("snapshots").put({savedAt:Date.now(),catalog:{version:1,records:[null]}},"/api/matrix");
      tx.oncomplete=()=>{db.close();resolve();};tx.onerror=()=>{db.close();reject(tx.error);};
    };
  }));
  await page.route("**/api/matrix",r=>r.abort());
  await page.route("**/api/matrix/cache",r=>r.fulfill({json:{catalog:null,saved_at:null}}));
  await page.goto("/?matrix");
  await expect(page.getByRole("alert")).toContainText("此工作台尚无可用的本地快照");
  await page.addInitScript(()=>{IDBFactory.prototype.open=()=>{throw new DOMException("Storage disabled","QuotaExceededError");};});
  await page.route("**/api/matrix",r=>r.fulfill({json:c}));
  await page.reload();
  await expect(page.getByRole("row").filter({has:page.getByRole("rowheader",{name:"SeqLoRA"})}).getByRole("cell").first()).toHaveText("74.00");
});

test("renders the migrated local catalog before sync when its original save time is unavailable",async({page})=>{
  const c=fixture();
  await open(page,c);
  await expect.poll(()=>storedCount(page)).toBe(c.records.length);
  await page.evaluate(()=>new Promise<void>((resolve,reject)=>{
    const r=indexedDB.deleteDatabase("ai-experiment.matrix");r.onsuccess=()=>resolve();r.onerror=()=>reject(r.error);
  }));
  await page.route("**/api/matrix/cache",r=>r.fulfill({json:{catalog:c,saved_at:null}}));
  await page.route("**/api/matrix",r=>r.fulfill({json:{...c,cache_info:{stale:true,saved_at:null}}}));
  await page.goto("/?matrix");
  await expect(page.getByText("本地缓存 · 已导入目录，更新时间待确认")).toBeVisible();
  await expect(page.locator(".matrix-cache-note time")).toHaveCount(0);
  await expect(page.getByRole("table")).toBeVisible();
});

test("keeps the requested order visible and allows an explicit switch to a registered tuning order", async ({ page }) => {
  await open(page, fixture());
  await page.route("**/api/matrix/targets?**", route => {
    const query = new URL(route.request().url()).searchParams;
    expect(query.has("order")).toBe(false);
    return route.fulfill({ json: { targets: ["a100","first"].map(machine => ({ machine,available:true, rows:[recipe] })) } });
  });
  const submitted: unknown[] = [];
  await page.route("**/api/matrix/trials", route => {
    const body = route.request().postDataJSON();
    submitted.push(body);
    return route.fulfill({ status:202, json:{request_id:body.request_id,status:"submitted",run_status:"queued"} });
  });
  await page.getByLabel("横轴").selectOption("lr");
  await page.getByLabel("顺序", {exact:true}).selectOption("2");
  await page.getByRole("button",{name:"为 SeqLoRA 添加学习率实验"}).click();
  const dialog = page.getByRole("dialog",{name:"添加学习率实验"});
  await dialog.getByLabel("自定义学习率").fill("3.712345e-5");
  await expect(dialog.getByLabel("实验顺序")).toHaveValue("reverse");
  await expect(dialog).toContainText("可选顺序为 primary");
  await expect(dialog.getByRole("button",{name:"加入队列"})).toBeDisabled();
  await dialog.getByLabel("实验顺序").selectOption("primary");
  await expect(dialog.getByRole("radio",{name:"first",exact:true})).toBeChecked();
  await dialog.getByRole("radio",{name:"a100",exact:true}).check();
  await dialog.getByRole("button",{name:"加入队列"}).click();
  await expect.poll(() => submitted.length).toBe(1);
  expect(submitted[0]).toMatchObject({task:"TRACE",model:"SeqLoRA",param:"base",scale:"r8",seed:42,
    order:"primary",machine:"a100",split:"dev",lr:3.712345e-5});
  await expect(page.getByLabel("顺序", {exact:true})).toHaveValue("2");
});

test("saves and clears local stars while remote sources are unavailable without redating scores", async ({page})=>{
  const c=fixture(), source=fixture(), savedAt=1_700_000_000;
  const fallback=()=>({...source, cache_info:{stale:true,saved_at:savedAt}});
  let starred=false;
  await open(page,c);
  await expect.poll(()=>storedCount(page)).toBe(c.records.length);
  await page.route("**/api/matrix",r=>r.fulfill({json:fallback()}));
  await page.route("**/api/matrix/stars",r=>{
    const choice=r.request().postDataJSON();
    starred=r.request().method()==="PUT";
    source.stars=starred?[choice]:[];
    source.defaults[0]={...c.defaults[0],...(starred?{...choice,selection:"manual"}:{})};
    return r.fulfill({json:{ok:true}});
  });
  await page.getByRole("button",{name:"刷新",exact:true}).click();
  const stamp=await page.locator(".matrix-cache-note time").getAttribute("datetime");
  await page.getByLabel("横轴").selectOption("lr");
  await page.getByRole("button",{name:"SeqLoRA · 2e-3 · 手选为最优学习率"}).click();
  await expect(page.getByRole("button",{name:"SeqLoRA · 2e-3 · 取消手选"})).toHaveAttribute("aria-pressed","true");
  await page.getByLabel("横轴").selectOption("task");
  const row=page.getByRole("row").filter({has:page.getByRole("rowheader",{name:"SeqLoRA"})});
  await expect(row.getByRole("cell").first()).toHaveText("99.00");
  await page.getByLabel("横轴").selectOption("lr");
  await page.getByRole("button",{name:"SeqLoRA · 2e-3 · 取消手选"}).click();
  await expect(page.getByRole("button",{name:"SeqLoRA · 2e-3 · 手选为最优学习率"})).toHaveAttribute("aria-pressed","false");
  expect(starred).toBe(false);
  await expect(page.locator(".matrix-cache-note time")).toHaveAttribute("datetime",stamp!);
});

test("edits and reorders a queued Matrix trial on its owning machine", async ({page}) => {
  const c = fixture();
  const a = {task:"TRACE",model:"SeqLoRA",scale:"r8",param:"base",order:"primary",seed:42,
    lr:.001,split:"dev" as const,status:"queued" as const,machine:"second",run_id:"trial"};
  c.records=[]; c.defaults=[]; c.activity=[a];
  await open(page,c,"?machine=first&matrix");
  const training={benchmark:a.task,method:a.model,scale:a.scale,param:a.param,split:a.split,seed:a.seed,lr:a.lr,order:a.order};
  const draft={display_name:"original",parameters:{training,runtime:{gpu_count:1}}};
  const row={...draft,id:"trial",status:"queued"};
  const writes: string[]=[];
  await page.route("**/api/machines/second/api/queue**",async route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    let reply: unknown={};
    if(req.method()==="GET") reply={runs:[{id:"a"},row,{id:"b"}],revision:7};
    else if(path.endsWith("/edit")) reply={...row,edit:{owner:req.postDataJSON().owner,revision:1,token:"t",draft}};
    else if(path.endsWith("/save")) {
      expect(req.postDataJSON().draft.parameters.training).toEqual({...training,lr:.002});
      writes.push("saved");
    } else if(path.endsWith("/order")) {
      expect(req.postDataJSON().revision).toBe(7);
      writes.push(req.postDataJSON().run_ids.join(","));
    } else if(req.method()==="DELETE") writes.push("removed");
    await route.fulfill({json:reply});
  });
  await page.getByRole("table").getByRole("button",{name:/QUEUED/}).first().click();
  const dialog=page.getByRole("dialog");
  for(const [name,expected] of [["移到队首","trial,a,b"],["移到队尾","a,b,trial"]]) {
    await dialog.getByRole("button",{name}).click();
    await expect.poll(()=>writes.at(-1)).toBe(expected);
  }
  await dialog.getByRole("button",{name:"改学习率"}).click();
  await dialog.getByLabel("新学习率").fill("2e-3");
  await dialog.getByRole("button",{name:"保存学习率"}).click();
  await expect.poll(()=>writes.at(-1)).toBe("saved");
  page.once("dialog", d=>d.accept());
  await dialog.getByRole("button",{name:"移出队列"}).click();
  await expect.poll(()=>writes.at(-1)).toBe("removed");
});
