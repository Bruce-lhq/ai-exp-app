import { test, expect, type Page } from '@playwright/test';
async function fixture(page: Page) {
  let saved:any={};
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    let body:any=[];
    if(path==='/api/settings/local')body={configured:true};
    if(path==='/api/connection')body={connected:true};
    if(path==='/api/queue')body={runs:[],paused:false};
    if(path==='/api/history')body=[{id:'h',name:'demo'}];
    if(path==='/api/workspace-sync')body={mode:'off',state:'idle',conflicts:[]};
    if(path==='/api/workspace-sync/view'){
      if(route.request().method()==='PUT')saved=route.request().postDataJSON();
      body=saved;
    }
    if(path==='/api/analysis/series')body={series:[{id:'h',name:'demo',points:[{x:1e9,y:40},{x:2e9,y:30}]}],metrics:['val_ppl','R_mean']};
    await route.fulfill({json:body});
  });
  return ()=>saved;
}
test('analysis remembers per-metric titles, shares settings and exports the same title',async({page})=>{
  const saved=await fixture(page);
  await page.addInitScript(()=>{
    if(!localStorage.getItem('analysis.settings'))localStorage.setItem('analysis.settings',JSON.stringify({title:'旧完整标题'}));
  });
  await page.goto('/');
  await page.getByRole('button',{name:'画图与列表',exact:true}).click();
  const prefix=page.getByLabel('标题前缀',{exact:true}),suffix=page.getByLabel('指标标题',{exact:true}),metric=page.getByLabel('指标',{exact:true});
  await expect(prefix).toHaveValue('旧完整标题');
  await expect(suffix).toHaveValue('val_ppl 图');
  await prefix.fill('llt5B');
  await suffix.fill('验证集困惑度');
  await metric.selectOption('R_mean');
  await expect(suffix).toHaveValue('R_mean 图');
  await suffix.fill('半径均值');
  await metric.selectOption('val_ppl');
  await expect(suffix).toHaveValue('验证集困惑度');
  await expect.poll(()=>saved().settings?.title).toBe('llt5B 验证集困惑度');
  const download=page.waitForEvent('download');
  await page.getByRole('button',{name:'下载 PNG',exact:true}).click();
  expect((await download).suggestedFilename()).toBe('llt5B 验证集困惑度.png');
  await page.reload();
  await page.getByRole('button',{name:'画图与列表',exact:true}).click();
  await expect(prefix).toHaveValue('llt5B');
  await expect(suffix).toHaveValue('验证集困惑度');
  await metric.selectOption('R_mean');
  await expect(suffix).toHaveValue('半径均值');
  await page.getByRole('button',{name:'还原当前指标标题',exact:true}).click();
  await expect(suffix).toHaveValue('R_mean 图');
  await expect.poll(()=>saved().settings?.title).toBe('llt5B R_mean 图');
  await prefix.fill('');
  await expect.poll(()=>saved().settings?.title).toBe('R_mean 图');
  // A fresh device has no local cache: shared split fields must win over defaults.
  await page.evaluate(()=>localStorage.clear());
  await page.reload();
  await page.getByRole('button',{name:'画图与列表',exact:true}).click();
  await expect(prefix).toHaveValue('');
  await expect(metric).toHaveValue('R_mean');
  await expect(suffix).toHaveValue('R_mean 图');
  await metric.selectOption('val_ppl');
  await expect(suffix).toHaveValue('验证集困惑度');
});
test('monitor migrates its own title and retains metric overrides independently across reload',async({page})=>{
  await fixture(page);
  await page.addInitScript(()=>{
    localStorage.setItem('monitor.title','旧监控标题');
    if(!localStorage.getItem('analysis.settings'))localStorage.setItem('analysis.settings',JSON.stringify({title:'画图标题'}));
  });
  await page.goto('/');
  const prefix=page.getByLabel('标题前缀',{exact:true}),suffix=page.getByLabel('指标标题',{exact:true}),metric=page.getByLabel('指标',{exact:true});
  await expect(prefix).toHaveValue('旧监控标题');
  await prefix.fill('monitor5B');
  await suffix.fill('监控困惑度');
  await metric.selectOption('R_mean');
  await expect(suffix).toHaveValue('R_mean 图');
  await suffix.fill('监控半径');
  await metric.selectOption('val_ppl');
  await expect(suffix).toHaveValue('监控困惑度');
  await page.reload();
  await expect(prefix).toHaveValue('monitor5B');
  await expect(suffix).toHaveValue('监控困惑度');
  await metric.selectOption('R_mean');
  await expect(suffix).toHaveValue('监控半径');
  await page.getByRole('button',{name:'还原当前指标标题',exact:true}).click();
  await expect(suffix).toHaveValue('R_mean 图');
  await page.getByRole('button',{name:'画图与列表',exact:true}).click();
  await expect(prefix).toHaveValue('画图标题');
  await expect(suffix).toHaveValue('val_ppl 图');
});
test('analysis token bounds default to auto and migrate the old cached range', async ({page}) => {
  await fixture(page);
  await page.addInitScript(() => {
    if (!localStorage.getItem('analysis.settings')) {
      localStorage.setItem('analysis.settings', JSON.stringify({metric:'val_ppl',xAxis:'tokens',xMin:0,xMax:10.75}));
      for (const v of [2,3,4]) localStorage.setItem(`analysis.settings.v${v}`, '1');
    }
  });
  await page.goto('/');
  await page.getByRole('button',{name:'画图与列表',exact:true}).click();
  await page.getByRole('button',{name:'图表设置',exact:true}).click();
  const bounds = page.locator('.chart-controls > div').first().getByRole('spinbutton');
  await expect(bounds.nth(0)).toHaveValue('');
  await expect(bounds.nth(1)).toHaveValue('');
  await bounds.nth(1).fill('2');
  await page.getByLabel('指标',{exact:true}).selectOption('R_mean');
  await page.getByLabel('指标',{exact:true}).selectOption('val_ppl');
  await expect(bounds.nth(1)).toHaveValue('2');
  await page.getByLabel('横轴',{exact:true}).selectOption('layer');
  await page.getByLabel('横轴',{exact:true}).selectOption('tokens');
  await expect(bounds.nth(0)).toHaveValue('');
  await expect(bounds.nth(1)).toHaveValue('');
});
