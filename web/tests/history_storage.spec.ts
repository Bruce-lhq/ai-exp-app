import {test, expect} from '@playwright/test';

test('storage scan never blocks history and reports automatic units with shared-space label', async ({page}) => {
  let ready = false;
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    let body: any = [];
    if (path === '/api/history') body = [{id:'h',name:'缓存历史实验',status:'completed',source:{kind:'local'},parameters:{}}];
    if (path === '/api/queue') body = {runs:[]};
    if (path === '/api/analysis/series') body = {series:[],warnings:[]};
    if (path === '/api/history/storage') {
      body = !ready ? {path:'/configured/runs',loading:true} :
        {path:'/configured/runs',loading:false,used_bytes:2.5e12,filesystem_available_bytes:20e12,updated_at:1791980000};
    }
    await route.fulfill({json:body});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'历史管理',exact:true}).click();
  await expect(page.getByText('缓存历史实验',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'统计中…',exact:true})).toBeDisabled();
  ready = true;
  await expect(page.getByText('2.5 TB',{exact:true})).toBeVisible();
  await expect(page.getByText('20 TB',{exact:true})).toBeVisible();
  await expect(page.getByText(/不代表个人剩余配额/)).toHaveCount(0);
  const storage = page.locator('.history-heading').getByLabel('云端空间占用');
  await expect(storage).toBeVisible();
  const titleBox = await page.getByRole('heading',{name:'历史管理',exact:true}).boundingBox();
  const storageBox = await storage.boundingBox();
  expect(storageBox!.x).toBeGreaterThanOrEqual(titleBox!.x + titleBox!.width);
  await page.setViewportSize({width:390,height:844});
  await expect(storage).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({path:'../.local/history-heading-mobile.png'});
});
