import { expect, test } from "@playwright/test";

test("uses minimal 3-tab posttrain fleet mode, shows Matrix labels, and switches cleanly to pretrain mode", async ({ page }) => {
  let currentMode = "posttrain";
  const modes = [
    {
      id: "pretrain",
      label: "预训练",
      pages: ["home", "configure", "monitor", "history", "analysis"],
      monitor_focus: "curve",
    },
    {
      id: "posttrain",
      label: "后训练 / 矩阵",
      pages: ["home", "matrix", "monitor"],
      monitor_focus: "timeline",
    },
  ];
  const machineItems: any[] = [
    {
      name: "gpu-a",
      label: "Primary Node",
      is_primary: true,
      configured: true,
      local_settings: { ssh_alias: "gpu-a", remote_runs_root: "/data/runs", remote_python: "python3", remote_agent: "/data/agent.pyz" },
    },
  ];
  let loads = 0;
  page.on("load", () => {
    loads++;
  });

  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const rawPath = new URL(req.url()).pathname;
    const path = rawPath.replace(/^\/api\/machines\/[^/]+\/api\//, "/api/");

    if (rawPath === "/api/workbench/mode") {
      if (req.method() === "PUT") currentMode = req.postDataJSON().current || currentMode;
      return route.fulfill({ json: { current: currentMode, modes } });
    }
    if (rawPath === "/api/machines") {
      return route.fulfill({
        json: {
          current: "gpu-a",
          primary: "gpu-a",
          names: machineItems.length > 1 ? machineItems.map((m) => m.name) : [],
          items: machineItems,
        },
      });
    }
    if (rawPath.startsWith("/api/machines/") && !rawPath.includes("/api/", 14) && req.method() === "PUT") {
      const targetName = decodeURIComponent(rawPath.split("/")[3]);
      const payload = req.postDataJSON();
      const existing = machineItems.find((m) => m.name === targetName);
      if (existing) Object.assign(existing, payload);
      else machineItems.push({ name: targetName, configured: true, ...payload });
      return route.fulfill({ json: { name: targetName, configured: true, ...payload } });
    }
    if (rawPath === "/api/auto-heal/config") {
      return route.fulfill({ json: { enabled: true, command: "claude -p", max_retries: 2, allow_code_fix: true, suppress_failure_notifications: true } });
    }
    if (rawPath === "/api/auto-heal/incidents") {
      return route.fulfill({
        json: {
          config: { enabled: true },
          incidents: [
            { id: "inc-1", machine: "gpu-a", run_id: "fail-1", display_name: "raw-fail", matrix_label: "SeqLoRA · TRACE · r8 · dev · primary · s42 · lr=1e-3", status: "requeued", tier: "ops", root_cause: "CUDA OOM", summary: "halved micro-batch" },
          ],
        },
      });
    }
    if (rawPath === "/api/fleet/monitor") {
      return route.fulfill({
        json: {
          running: [
            {
              id: "run-trace-1",
              machine: "gpu-a",
              display_name: "raw-internal-id",
              matrix_label: "SeqLoRA · TRACE · r8 · dev · primary · s42 · lr=3e-4",
              status: "running",
              gpu_ids: [0],
              progress: "阶段 4/8",
              same_gpu_eval: true,
            },
          ],
          queues: [
            {
              machine: "gpu-a",
              paused: false,
              revision: 1,
              runs: [
                { id: "q-1", machine: "gpu-a", display_name: "raw-q1", matrix_label: "O-LoRA · TRACE · r8 · dev · primary · s42 · lr=1e-4", gpu_count: 1 },
              ],
            },
          ],
          machines: [
            { name: "gpu-a", scheduler_fresh: true, running_count: 1, queued_count: 1 },
          ],
        },
      });
    }
    if (rawPath === "/api/fleet") {
      return route.fulfill({
        json: {
          machines: [
            {
              name: "gpu-a",
              error: null,
              sampled_at: 1_700_000_000,
              scheduler_fresh: true,
              queued_count: 1,
              failed_count: 0,
              active_runs: [
                {
                  id: "run-trace-1",
                  display_name: "raw-internal-id",
                  matrix_label: "SeqLoRA · TRACE · r8 · dev · primary · s42 · lr=3e-4",
                  status: "running",
                  gpu_ids: [0],
                  progress: "阶段 4/8",
                  same_gpu_eval: true,
                },
              ],
              cards: [
                { index: 0, model: "NVIDIA H100", utilization: 94, used: 58000, total: 81559, processes: 2 },
                { index: 1, model: "NVIDIA H100", utilization: 0, used: 10, total: 81559, processes: 1 },
              ],
            },
            {
              name: "gpu-unconfirmed",
              error: null,
              sampled_at: 1_700_000_000,
              scheduler_fresh: false,
              queued_count: 0,
              failed_count: 0,
              active_runs: [],
              cards: [
                { index: 0, model: "NVIDIA A100", utilization: 99, used: 27000, total: 40960, processes: 1 },
              ],
            },
          ],
        },
      });
    }
    if (path === "/api/settings/local") {
      return route.fulfill({ json: { configured: true, local_settings: machineItems[0].local_settings } });
    }
    if (path === "/api/connection") return route.fulfill({ json: { connected: true } });
    if (path === "/api/runs/run-trace-1") return route.fulfill({ json: { id: "run-trace-1", display_name: "SeqLoRA · TRACE · r8 · dev · primary · s42 · lr=3e-4", status: "running" } });
    if (path.endsWith("/log")) return route.fulfill({ json: { text: "stage 4 running" } });
    if (path.endsWith("/results")) return route.fulfill({ json: { files: {} } });
    if (path === "/api/queue") return route.fulfill({ json: { runs: [], paused: false } });
    if (path === "/api/history" || rawPath === "/api/fleet/history") return route.fulfill({ json: [{ id: "h1", name: "基线实验" }] });
    if (path === "/api/analysis/series") return route.fulfill({ json: { series: [], warnings: [] } });
    return route.fulfill({ json: [] });
  });

  await page.goto("/");
  const initialLoads = loads;

  // Posttrain mode has ONLY 3 sidebar tabs (首页 / Matrix / 运行监控) and hides topbar single-machine selector.
  await expect(page.locator("nav button")).toHaveText(["首页", "Matrix", "运行监控"]);
  await expect(page.getByLabel("当前机器")).toHaveCount(0);

  // Fleet Home shows Matrix-aligned label, distinguishes verified external process vs unsynced scheduler.
  await expect(page.getByText("SeqLoRA · TRACE · r8 · dev · primary · s42 · lr=3e-4")).toBeVisible();
  await expect(page.getByText("同卡训评")).toBeVisible();
  await expect(page.getByText("外部进程 (1)")).toBeVisible();
  await expect(page.getByText("调度未同步")).toBeVisible();
  await expect(page.getByText("1 个进程")).toBeVisible();

  // Clicking the active run chip opens FleetMonitorPage directly (no top big chart, shows Running + Queue + Auto-Heal drawer).
  await page.getByRole("button", { name: /SeqLoRA · TRACE · r8/ }).click();
  await expect(page.getByRole("heading", { name: "全舰队运行监控", exact: true })).toBeVisible();
  await expect(page.locator(".live-chart-panel")).toHaveCount(0);
  await expect(page.getByText("stage 4 running")).toBeVisible();
  await expect(page.getByText("O-LoRA · TRACE · r8 · dev · primary · s42 · lr=1e-4")).toBeVisible();

  // Open AI Auto-Heal incident drawer.
  await page.getByRole("button", { name: /AI 自愈/ }).click();
  await expect(page.getByText("CUDA OOM")).toBeVisible();
  await expect(page.getByText("已自动重挂")).toBeVisible();

  // Switch to pretrain mode: full 5 tabs appear (no Matrix), add a second GPU server, switch without full-page reload.
  await page.getByRole("group", { name: "实验模式" }).getByRole("button", { name: "预训练", exact: true }).click();
  await expect(page.locator("nav button")).toHaveText(["首页", "配置实验", "运行监控", "历史管理", "画图与列表"]);

  await page.getByRole("button", { name: "工作空间设置", exact: true }).click();
  await page.getByRole("button", { name: "新增 GPU 服务器" }).click();
  await page.getByLabel("服务器标识").fill("gpu-b");
  await page.getByLabel("云端实验目录", { exact: true }).fill("/nvme/work/runs");
  await page.getByRole("button", { name: "创建服务器" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);

  await page.locator("nav").getByRole("button", { name: "历史管理", exact: true }).click();
  await page.getByLabel("当前机器").selectOption("gpu-a");
  await expect(page.getByRole("heading", { name: "历史管理", exact: true })).toBeVisible();
  expect(loads).toBe(initialLoads);
});

test("retains Matrix filters across tab switches, supports batch LRs, and deep-links cell runs to Fleet Monitor", async ({ page }) => {
  const catalog = {
    version: 1,
    tasks: [{ id: "TRACE", label: "TRACE", orders: ["primary", "reverse"] }],
    models: [{ id: "SeqLoRA", label: "SeqLoRA" }],
    scales: ["r8"],
    defaults: [],
    records: [{ task: "TRACE", model: "SeqLoRA", scale: "r8", param: "base", lr: 0.001, split: "dev", seed: 42, order: "primary", metrics: { AA: 75 }, source: "s1" }],
    activity: [{ task: "TRACE", model: "SeqLoRA", scale: "r8", param: "base", lr: 0.001, split: "dev", seed: 42, order: "primary", machine: "gpu-b", run_id: "run-99", status: "running" }],
  };
  const submitted: any[] = [];
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const rawPath = new URL(req.url()).pathname;
    const path = rawPath.replace(/^\/api\/machines\/[^/]+\/api\//, "/api/");
    if (path === "/api/matrix") return route.fulfill({ json: catalog });
    if (path === "/api/machines") return route.fulfill({ json: { current: "gpu-a", primary: "gpu-a", names: ["gpu-a", "gpu-b"] } });
    if (path === "/api/matrix/targets") {
      return route.fulfill({
        json: { targets: [{ machine: "gpu-b", available: true, rows: [{ task: "TRACE", model: "SeqLoRA", scale: "r8", param: "base", split: "dev", orders: ["primary"], seeds: [42] }] }] },
      });
    }
    if (path === "/api/matrix/trials") {
      const body = req.postDataJSON();
      submitted.push(body);
      return route.fulfill({ status: 202, json: { request_id: body.request_id, status: "submitted", run_id: body.request_id } });
    }
    if (rawPath === "/api/fleet/monitor") {
      return route.fulfill({
        json: {
          running: [{ id: "run-99", machine: "gpu-b", display_name: "Matrix Run 99", status: "running" }],
          queues: [],
          machines: [{ name: "gpu-b", scheduler_fresh: true, running_count: 1, queued_count: 0 }],
        },
      });
    }
    if (path === "/api/settings/local") return route.fulfill({ json: { configured: true } });
    if (path === "/api/connection") return route.fulfill({ json: { connected: true } });
    if (path === "/api/runs/run-99") return route.fulfill({ json: { id: "run-99", display_name: "Matrix Run 99", status: "running" } });
    if (path.endsWith("/log")) return route.fulfill({ json: { text: "matrix run 99 live log" } });
    if (path.endsWith("/results")) return route.fulfill({ json: { files: {} } });
    return route.fulfill({ json: [] });
  });

  await page.goto("/?matrix");
  await page.getByLabel("横轴").selectOption("lr");

  await page.getByRole("button", { name: "为 SeqLoRA 添加学习率实验" }).click();
  await page.getByLabel("自定义学习率").fill("1e-4, 3e-4, 1e-3");
  await expect(page.getByText("共 3 个候选")).toBeVisible();
  await page.getByRole("button", { name: "加入队列", exact: true }).click();
  await expect.poll(() => submitted.length).toBe(3);
  expect(submitted.map((s) => s.lr)).toEqual([0.0001, 0.0003, 0.001]);

  await page.locator(".matrix-score").first().click();
  await page.getByRole("button", { name: /查看监控与日志/ }).click();
  await expect(page.getByText("matrix run 99 live log")).toBeVisible();

  await page.locator("nav").getByRole("button", { name: "Matrix", exact: true }).click();
  await expect(page.getByLabel("横轴")).toHaveValue("lr");
});
