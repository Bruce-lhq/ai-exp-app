import {test, expect} from '@playwright/test';

test('dragged history order persists and is shared by both history pickers', async ({page}) => {
  let ids = ['new','old'];
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    let body: any = [];
    if (path === '/api/history') body = ids.map(id => ({id,name:id,status:'completed',source:{kind:'local'},parameters:{}}));
    if (path === '/api/history/order') {ids = route.request().postDataJSON().ids; body = {ids};}
    if (path === '/api/history/storage') body = {used_bytes:1e12,filesystem_available_bytes:20e12,loading:false};
    if (path === '/api/queue') body = {runs:[]};
    if (path === '/api/analysis/series') body = {series:[],warnings:[]};
    await route.fulfill({json:body});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'历史管理',exact:true}).click();
  const titles = page.locator('.history-title button[title="重命名实验"]');
  await expect(titles).toHaveText(['new','old']);
  await page.getByRole('button',{name:'拖动排序 old',exact:true}).dragTo(page.locator('article').filter({has:page.getByRole('button',{name:'拖动排序 new',exact:true})}));
  await expect.poll(() => ids).toEqual(['old','new']);
  await expect(titles).toHaveText(['old','new']);
  await page.reload();
  await page.getByRole('button',{name:'历史管理',exact:true}).click();
  await expect(titles).toHaveText(['old','new']);
  await page.getByRole('button',{name:'画图与列表',exact:true}).click();
  await page.locator('.history-picker summary').click();
  await expect(page.locator('.history-picker label')).toHaveText(['old','new']);
  await page.getByRole('button',{name:'运行监控',exact:true}).click();
  await page.getByText('历史对照（0）',{exact:true}).click();
  await expect(page.locator('details').filter({has:page.getByText('历史对照（0）',{exact:true})}).locator('label')).toHaveText(['old','new']);
});
