import { expect, test } from '@playwright/test';

for (const mobile of [false, true]) {
test.describe(mobile ? 'mobile' : 'desktop', () => {
test.use({ hasTouch: mobile, isMobile: mobile, viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 1000 } });
test('parameter count and automatic widths update locally, preserve overrides and clear when invalid or switching projects', async ({ page }) => {
  let validations = 0, schemaReads = 0, offline = false;
  const fields = [
    { key: 'channels', kind: 'integer', default: 0, has_default: true },
    { key: 'layers', kind: 'integer', default: 2, has_default: true },
    { key: 'width', kind: 'integer', default: 0, has_default: true,
      layerwise: { length_field: 'layers', element_type: 'integer' } },
  ];
  const preview = {
    version: 1,
    automatic: { channels: { sentinel: 0, value: 512 }, width: { sentinel: 0, value: ['*', 4, ['param', 'channels']] } },
    parameter_count: ['sum_layers', ['param', 'layers'], ['*', ['param', 'channels'], ['layer', 'width']]],
  };
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (offline) { await route.abort(); return; }
    let body: any = [];
    if (path === '/api/settings/local') body = { configured: true };
    if (path === '/api/connection') body = { connected: true };
    if (path === '/api/queue') body = { runs: [], paused: false, revision: 0 };
    if (path === '/api/projects') body = [{ id: 'p', name: 'scalable', is_default: true }, { id: 'q', name: 'other' }];
    if (path.endsWith('/schema')) { schemaReads++; body = { fields, preview: path.includes('/p/') ? preview : null }; }
    if (path.endsWith('/editor-initial')) body = { training: { channels: 0, layers: 2, width: 0 }, runtime: { gpu_count: 1 } };
    if (path.endsWith('/parameter-display') || path.endsWith('/inspect')) body = {};
    if (path.endsWith('/parameters/validate')) { validations++; body = { parameters: route.request().postDataJSON().parameters, errors: [], warnings: [] }; }
    await route.fulfill({ json: body });
  });
  page.on('dialog', dialog => dialog.accept());
  await page.goto('/');
  await page.getByRole('button', { name: '配置实验', exact: true }).click();
  const count = page.getByLabel('当前配置参数量');
  await expect(count).toHaveText('参数量 2.10M');
  await expect(page.getByLabel('width', { exact: true })).toHaveValue('2.048K');
  await expect(page.getByText('自动 · 随参数自动调整')).toHaveCount(2);
  await page.screenshot({ path: `/tmp/aiexp-parameter-preview-${mobile ? 'mobile' : 'desktop'}.png`, fullPage: true });
  await page.getByLabel('channels', { exact: true }).fill('256');
  await expect(count).toHaveText('参数量 524.29K');
  await expect(page.getByLabel('width', { exact: true })).toHaveValue('1.024K');
  await page.getByLabel('width', { exact: true }).fill('4K');
  await expect(count).toHaveText('参数量 2.05M');
  await page.getByLabel('channels', { exact: true }).fill('128');
  await expect(page.getByLabel('width', { exact: true })).toHaveValue('4K');
  await expect(count).toHaveText('参数量 1.02M');
  await page.getByRole('button', { name: 'width 恢复自动', exact: true }).click();
  await expect(page.getByLabel('width', { exact: true })).toHaveValue('512');
  await expect(count).toHaveText('参数量 131.07K');
  offline = true;
  await page.getByLabel('channels', { exact: true }).fill('256');
  await expect(count).toHaveText('参数量 524.29K');
  await page.getByLabel('width', { exact: true }).fill('[0,1024]');
  await expect(count).toHaveText('参数量 524.29K');
  await page.getByLabel('layers', { exact: true }).fill('3');
  await expect(count).toHaveText('参数量 —');
  await page.getByLabel('layers', { exact: true }).fill('2');
  await page.getByLabel('channels', { exact: true }).fill('invalid');
  await expect(count).toHaveText('参数量 —');
  expect(schemaReads).toBe(1);
  expect(validations).toBe(0);
  offline = false;
  await page.getByLabel('channels', { exact: true }).fill('256');
  await page.getByLabel('常用项目').selectOption('q');
  await expect(count).toHaveText('参数量 —');
  await expect(page.getByRole('button', { name: 'width 恢复自动', exact: true })).toHaveCount(0);
});
test('token budget schedules preserve automatic markers through preset save and cached reload', async ({ page }) => {
  let validations = 0, schemaReads = 0;
  let saved: any;
  const initial = { training: { max_tokens: 1e10, warmup_tokens: null, eval_every_tokens: 0,
    save_every_tokens: 0, log_every_tokens: 0, lr_decay_tokens: 0, ca_lambda_decay_tokens: 0 }, runtime: { gpu_count: 1 } };
  const fields = Object.entries(initial.training).map(([key, value]) => ({
    key, kind: 'integer', default: value, has_default: true, nullable: key === 'warmup_tokens',
  }));
  const preview = { version: 1, parameter_count: 100, automatic: {
    warmup_tokens: { sentinel: null, value: ['floor', ['*', 0.01, ['param', 'max_tokens']]] },
    eval_every_tokens: { sentinel: 0, value: ['floor', ['*', 0.005, ['param', 'max_tokens']]] },
    save_every_tokens: { sentinel: 0, value: ['floor', ['*', 0.005, ['param', 'max_tokens']]] },
    log_every_tokens: { sentinel: 0, value: ['floor', ['*', 0.001, ['param', 'max_tokens']]] },
    lr_decay_tokens: { sentinel: 0, value: ['param', 'max_tokens'] },
    ca_lambda_decay_tokens: { sentinel: 0, value: ['param', 'max_tokens'] },
  } };
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    let body: any = [];
    if (path === '/api/settings/local') body = { configured: true };
    if (path === '/api/connection') body = { connected: true };
    if (path === '/api/queue') body = { runs: [], paused: false, revision: 0 };
    if (path === '/api/projects') body = [{ id: 'p', name: 'scalable', is_default: true }];
    if (path.endsWith('/schema')) { schemaReads++; body = { fields, preview }; }
    if (path.endsWith('/editor-initial')) body = saved?.parameters || initial;
    if (path.endsWith('/parameter-display') || path.endsWith('/inspect')) body = {};
    if (path.endsWith('/parameters/validate')) { validations++; body = { parameters: route.request().postDataJSON().parameters, errors: [], warnings: [] }; }
    if (path.endsWith('/presets')) {
      if (route.request().method() === 'POST') { saved = { id: 'budget', ...route.request().postDataJSON() }; body = saved; }
      else body = saved ? [saved] : [];
    }
    await route.fulfill({ json: body });
  });
  page.on('dialog', dialog => dialog.type() === 'prompt' ? dialog.accept('budget-auto') : dialog.accept());
  const input = (key: string) => page.getByLabel(key, { exact: true });
  async function open() {
    await page.goto('/');
    await page.getByRole('button', { name: '配置实验', exact: true }).click();
    await expect(input('warmup_tokens')).toHaveValue(saved ? '10M' : '100M');
  }
  await open();
  await input('max_tokens').fill('1B');
  for (const [key, value] of Object.entries({ warmup_tokens: '10M', eval_every_tokens: '5M', save_every_tokens: '5M',
    log_every_tokens: '1M', lr_decay_tokens: '1B', ca_lambda_decay_tokens: '1B' })) await expect(input(key)).toHaveValue(value);
  await input('eval_every_tokens').fill('7M');
  await input('max_tokens').fill('2B');
  await expect(input('eval_every_tokens')).toHaveValue('7M');
  await expect(input('warmup_tokens')).toHaveValue('20M');
  await page.getByRole('button', { name: 'eval_every_tokens 恢复自动', exact: true }).click();
  await expect(input('eval_every_tokens')).toHaveValue('10M');
  await input('warmup_tokens').fill('30M');
  await input('max_tokens').fill('1B');
  await expect(input('warmup_tokens')).toHaveValue('30M');
  await page.getByRole('button', { name: 'warmup_tokens 恢复自动', exact: true }).click();
  await expect(input('warmup_tokens')).toHaveValue('10M');
  expect(validations).toBe(0);
  expect(schemaReads).toBe(1);
  await page.getByRole('button', { name: '另存为新参数组', exact: true }).click();
  await expect(page.getByRole('button', { name: 'budget-auto', exact: true })).toBeVisible();
  expect(saved.parameters.training).toEqual({ ...initial.training, max_tokens: 1e9 });
  expect(validations).toBe(1);
  await page.reload();
  await page.getByRole('button', { name: '配置实验', exact: true }).click();
  await expect(input('warmup_tokens')).toHaveValue('10M');
  await expect(input('eval_every_tokens')).toHaveValue('5M');
  await input('max_tokens').fill('2B');
  await page.getByRole('button', { name: 'budget-auto', exact: true }).click();
  await expect(input('max_tokens')).toHaveValue('1B');
  await expect(input('warmup_tokens')).toHaveValue('10M');
  expect(saved.parameters.training.warmup_tokens).toBeNull();
  expect(saved.parameters.training.eval_every_tokens).toBe(0);
  expect(validations).toBe(1);
  expect(schemaReads).toBe(2);
});
});
}
