import {test, expect} from '@playwright/test';

for (const source of ['local', 'remote']) {
  test(`${source} history offers only applicable deletion targets and requires confirmation`, async ({page}) => {
    let previewScope = '', confirmed = false;
    const record = {id:'h',name:'测试实验',source:{kind:source},status:'completed',parameters:{},checkpoint_sync_status:'pending'};
    page.on('dialog', () => {throw new Error('Deletion must not use a prompt');});
    await page.route('**/api/**', async route => {
      const path = new URL(route.request().url()).pathname;
      let body: any = [];
      if (path === '/api/history') body = [record];
      if (path === '/api/queue') body = {runs:[]};
      if (path === '/api/analysis/series') body = {series:[],warnings:[]};
      if (path.endsWith('/delete-preview')) {
        previewScope = route.request().postDataJSON().scope;
        body = {confirmation_token:'confirmed-target',targets:['/runs/example'],scope:previewScope};
      }
      if (path.endsWith('/delete-confirm')) {
        confirmed = true;
        Object.assign(record, {remote_deleted:true});
        body = {deleted:true};
      }
      await route.fulfill({json:body});
    });
    await page.goto('/');
    await page.getByRole('button', {name:'历史管理',exact:true}).click();
    await expect(page.getByText('checkpoint 后台同步中')).toHaveCount(0);
    await page.getByTitle('删除实验文件').click();
    await expect(page.getByRole('button',{name:'本地缓存',exact:true})).toBeVisible();
    await expect(page.getByRole('button',{name:'云端目录',exact:true})).toHaveCount(source === 'remote' ? 1 : 0);
    expect(previewScope).toBe('');
    await page.getByRole('button',{name:source === 'remote' ? '云端目录' : '本地缓存',exact:true}).click();
    await expect(page.getByText('/runs/example', {exact:true})).toBeVisible();
    expect(confirmed).toBe(false);
    expect(previewScope).toBe(source === 'remote' ? 'remote' : 'local');
    await page.getByRole('button',{name:'确认永久删除',exact:true}).click();
    await expect.poll(() => confirmed).toBe(true);
    if (source === 'remote') {
      await expect(page.getByRole('button',{name:'载入续跑到编辑区',exact:true})).toHaveCount(0);
      await expect(page.getByRole('button',{name:'同步最终文件',exact:true})).toBeDisabled();
    }
  });
}
