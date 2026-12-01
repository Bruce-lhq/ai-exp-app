import { expect, test } from "@playwright/test";

for (const phone of [false, true]) {
  test(`ETA is calculated on the ${phone ? "phone" : "desktop"} client after first eval`, async ({ page }) => {
    if (phone) await page.setViewportSize({ width: 390, height: 844 });
    const timing = {
      target_tokens: 5e9,
      first_train: { tokens: 1e7, elapsed_s: 300 },
      first_eval: null as { tokens: number; elapsed_s: number } | null,
      latest: { tokens: 2e9, elapsed_s: 21600 },
    };
    let status = "running";
    const logRequests: string[] = [];
    await page.route("**/api/**", async route => {
      const path = new URL(route.request().url()).pathname;
      let body: unknown = [];
      if (path === "/api/settings/local") body = { configured: true };
      if (path === "/api/connection") body = { connected: true };
      if (path === "/api/queue") body = { runs: [], paused: false, revision: 0 };
      if (path === "/api/analysis/series") body = { series: [], metrics: ["val_ppl"], warnings: [] };
      if (path === "/api/runs") body = [{ id: "eta-run", display_name: "ETA-demo", status,
        progress: "2B/5B", remaining: "1m", progress_timing: timing }];
      if (path.includes("/log")) logRequests.push(path);
      await route.fulfill({ json: body });
    });
    await page.goto("/");
    const row = page.locator(".run-row").filter({ hasText: "ETA-demo" });
    await expect(row).toContainText("剩余 估算中");
    timing.first_eval = { tokens: 5e7, elapsed_s: 900 };
    await expect(row).toContainText("剩余 8h51m", { timeout: 10000 });
    // A newly resumed attempt must wait for its own eval.
    timing.first_train = { tokens: 2e9, elapsed_s: 60 };
    timing.first_eval = null;
    timing.latest = { tokens: 2.1e9, elapsed_s: 180 };
    await expect(row).toContainText("剩余 估算中", { timeout: 10000 });
    timing.first_eval = { tokens: 2.05e9, elapsed_s: 120 };
    await expect(row).toContainText("剩余 58m", { timeout: 10000 });
    status = "paused";
    await expect(row).not.toContainText("剩余", { timeout: 10000 });
    expect(logRequests).toEqual([]);
  });
}
