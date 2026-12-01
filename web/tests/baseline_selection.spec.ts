import { expect, test } from '@playwright/test';

for (const phone of [false, true]) test(`baseline is restricted to selected history on ${phone ? 'phone' : 'desktop'}`, async ({page}) => {
  if (phone) await page.setViewportSize({width:390,height:844});
  const requests:any[]=[];
  await page.addInitScript(()=>localStorage.setItem('analysis.ids',JSON.stringify(['a','b'])));
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;let body:any=[];
    if(path==='/api/settings/local')body={configured:true};
    if(path==='/api/queue')body={runs:[],paused:false};
    if(path==='/api/history')body=['a','b','c'].map(id=>({id,name:`experiment-${id}`,visibility:'visible'}));
    if(path==='/api/templates')body=[{id:'default',name:'默认模板',columns:[{id:'name',kind:'name',title:'实验'}]}];
    if(path==='/api/analysis/series')body={series:[],warnings:[],metrics:['val_ppl']};
    if(path==='/api/analysis/table') {requests.push(route.request().postDataJSON());body={headers:['实验'],rows:[],warnings:[]};}
    await route.fulfill({json:body});
  });
  await page.goto('/');
  await page.locator('nav').getByRole('button',{name:'画图与列表',exact:true}).click();
  await page.getByRole('tab',{name:'列表',exact:true}).click();
  const baseline=page.getByRole('combobox',{name:'Baseline',exact:true});
  await expect(baseline.locator('option')).toHaveText(['未选择','experiment-a','experiment-b']);
  await baseline.selectOption('b');
  await expect.poll(()=>requests.at(-1)?.baseline_id).toBe('b');
  expect(requests.at(-1).history_ids).toEqual(['b','a']);
  await page.locator('.history-picker summary').click();
  const marker=requests.length;
  await page.locator('.history-picker label').filter({hasText:'experiment-b'}).getByRole('checkbox').uncheck();
  await expect(baseline).toHaveValue('');
  await expect(baseline.locator('option')).toHaveText(['未选择','experiment-a']);
  await expect.poll(()=>requests.at(-1)?.history_ids).toEqual(['a']);
  for(const request of requests.slice(marker)) {
    expect(request.baseline_id).toBeNull();expect(request.history_ids).not.toContain('b');
  }
  await page.locator('.history-picker label').filter({hasText:'experiment-a'}).getByRole('checkbox').uncheck();
  await expect(baseline.locator('option')).toHaveText(['未选择']);
});
