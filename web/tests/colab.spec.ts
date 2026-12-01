import { expect, test } from "@playwright/test";

test("shows Colab chip, lists/creates sessions in Colab dialog, and releases runtime with force fallback", async ({ page }) => {
  const createdPayloads: any[] = [];
  const stopPayloads: any[] = [];
  let colabStopped = false;

  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const rawPath = new URL(req.url()).pathname;

    if (rawPath === "/api/workbench/mode") {
      return route.fulfill({
        json: {
          current: "pretrain",
          modes: [{ id: "pretrain", label: "预训练", pages: ["home", "configure", "monitor", "history", "analysis"] }],
        },
      });
    }
    if (rawPath === "/api/machines") {
      return route.fulfill({
        json: {
          current: "gpu-a",
          primary: "gpu-a",
          names: colabStopped ? ["gpu-a"] : ["gpu-a", "colab-smoke"],
          items: [
            { name: "gpu-a", label: "Primary", is_primary: true, configured: true, local_settings: { ssh_alias: "gpu-a" } },
          ],
        },
      });
    }
    if (rawPath === "/api/fleet") {
      return route.fulfill({
        json: {
          machines: colabStopped
            ? [
                { name: "gpu-a", label: "Primary", error: null, sampled_at: 1_700_000_000, cards: [] },
              ]
            : [
                { name: "gpu-a", label: "Primary", error: null, sampled_at: 1_700_000_000, cards: [] },
                {
                  name: "colab-smoke",
                  label: "Colab · T4",
                  note: "临时运行时：释放后远端文件全部丢失",
                  colab: { session: "smoke", accelerator: "T4", high_mem: false },
                  error: null,
                  sampled_at: 1_700_000_000,
                  cards: [{ index: 0, model: "Tesla T4", utilization: 10, used: 1024, total: 15360, processes: 1 }],
                },
              ],
        },
      });
    }
    if (rawPath === "/api/colab" && req.method() === "GET") {
      return route.fulfill({
        json: {
          binary: "/Users/test/.local/bin/colab",
          sessions: [{ name: "smoke", endpoint: "m-s-1", hardware: "T4", shape: "STANDARD", variant: "GPU" }],
          usage: "Compute units: 42.0",
          machines: [{ machine: "colab-smoke", session: "smoke", accelerator: "T4", alive: true }],
        },
      });
    }
    if (rawPath === "/api/colab/sessions" && req.method() === "POST") {
      const payload = req.postDataJSON();
      createdPayloads.push(payload);
      return route.fulfill({
        json: {
          machine: `colab-${payload.session}`,
          session: payload.session,
          accelerator: payload.gpu || "CPU",
          python: "/usr/bin/python3",
          gpus: [],
          origin: "created",
        },
      });
    }
    if (rawPath === "/api/colab/sessions/smoke/stop" && req.method() === "POST") {
      const payload = req.postDataJSON();
      stopPayloads.push(payload);
      if (!payload.force) {
        return route.fulfill({ status: 403, json: { detail: "仍有 1 个运行中实验，确认丢弃请加 --force" } });
      }
      colabStopped = true;
      return route.fulfill({ json: { session: "smoke", machine: "colab-smoke", stopped: true, removed_machine: true } });
    }
    if (rawPath === "/api/settings/local") {
      return route.fulfill({ json: { configured: true, local_settings: { ssh_alias: "gpu-a" } } });
    }
    if (rawPath === "/api/fleet/notifications") return route.fulfill({ json: [] });
    return route.fulfill({ json: {} });
  });

  await page.goto("/");

  await expect(page.getByText("Colab · T4").first()).toBeVisible();
  await page.getByRole("button", { name: "Colab", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Google Colab 运行时（实验性）" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText("Compute units: 42.0")).toBeVisible();
  await expect(dialog.getByText("m-s-1").or(dialog.getByText("smoke"))).toBeVisible();

  await dialog.locator("#colab-session-input").fill("exp-l4");
  await dialog.locator("#colab-gpu-select").selectOption("L4");
  await dialog.getByRole("button", { name: "创建并接入运行时" }).click();

  await expect(dialog.getByText("已接入 colab-exp-l4")).toBeVisible();
  expect(createdPayloads).toEqual([{ session: "exp-l4", gpu: "L4", high_mem: false, attach: false }]);

  await dialog.getByRole("button", { name: "关闭", exact: true }).last().click();
  await expect(dialog).toHaveCount(0);

  let dialogCount = 0;
  page.on("dialog", async (confirmDialog) => {
    dialogCount += 1;
    await confirmDialog.accept();
  });

  await page.getByRole("button", { name: "释放 colab-smoke 运行时" }).click();
  await expect.poll(() => stopPayloads.length).toBe(2);
  expect(dialogCount).toBe(2);
  expect(stopPayloads).toEqual([
    { keep_machine: false, force: false },
    { keep_machine: false, force: true },
  ]);
  await expect(page.getByText("colab-smoke")).toHaveCount(0);
});
