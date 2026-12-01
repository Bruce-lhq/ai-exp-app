import { expect, test } from '@playwright/test';

test('non-first queued run can move to front while preserving the other order', async ({ page }) => {
  let order=['a','b','c'];let revision=7;let submitted:any;
  const runs=Object.fromEntries(order.map(id=>[id,{id,display_name:`queued-${id}`,status:'queued',parameters:{runtime:{gpu_count:1}}}]));
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;let body:any=[];
    if(path==='/api/settings/local')body={configured:true};
    if(path==='/api/connection')body={connected:true};
    if(path==='/api/queue/order'){
      submitted=route.request().postDataJSON();
      expect(submitted.revision).toBe(revision);
      order=submitted.run_ids;revision++;
      body={ok:true};
    }
    if(path==='/api/queue')body={runs:order.map(id=>runs[id]),revision,paused:true};
    if(path==='/api/analysis/series')body={series:[],metrics:['val_ppl'],warnings:[]};
    await route.fulfill({json:body});
  });
  await page.goto('/');
  const rows=page.locator('.queue-row');
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(0).getByRole('button',{name:'移到首位',exact:true})).toHaveCount(0);
  await expect(rows.nth(1).getByRole('button',{name:'移到首位',exact:true})).toBeVisible();
  await rows.filter({hasText:'queued-c'}).getByRole('button',{name:'移到首位',exact:true}).click();
  await expect.poll(()=>submitted?.run_ids).toEqual(['c','a','b']);
  await expect(rows.nth(0)).toContainText('queued-c');
  await expect(rows.nth(0).getByRole('button',{name:'移到首位',exact:true})).toHaveCount(0);
  await page.reload();
  await expect(rows.nth(0)).toContainText('queued-c');
  await expect(rows.nth(1)).toContainText('queued-a');
  await expect(rows.nth(2)).toContainText('queued-b');
});

test('preset rename updates its label and export filename without replacing editor values', async ({ page }) => {
  let preset={id:'one',project_id:'p',name:'originalpreset',parameters:{training:{lr:.001},runtime:{gpu_count:1}}};
  let submitted:any;
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;let body:any=[];
    if(path==='/api/settings/local')body={configured:true};
    if(path==='/api/connection')body={connected:true};
    if(path==='/api/queue')body={runs:[],paused:false,revision:0};
    if(path==='/api/projects')body=[{id:'p',name:'demo',is_default:true}];
    if(path.endsWith('/schema'))body={fields:[{key:'lr',kind:'number',default:.001,has_default:true}]};
    if(path.endsWith('/editor-initial'))body=preset.parameters;
    if(path.endsWith('/parameter-display')||path.endsWith('/inspect'))body={};
    if(path.endsWith('/presets'))body=[preset];
    if(path.endsWith('/presets/one')&&route.request().method()==='PATCH'){
      submitted=route.request().postDataJSON();preset={...preset,name:submitted.name};body=preset;
    }
    await route.fulfill({json:body});
  });
  async function open(){
    await page.goto('/');
    await page.getByRole('button',{name:'配置实验',exact:true}).click();
  }
  await open();
  await page.getByRole('button',{name:'originalpreset',exact:true}).click();
  await page.getByLabel('lr',{exact:true}).fill('0.002');
  page.once('dialog',dialog=>{expect(dialog.defaultValue()).toBe('originalpreset');return dialog.accept('  renamed  ');});
  await page.getByRole('button',{name:'重命名参数组 originalpreset',exact:true}).click();
  await expect(page.locator('.preset.selected').getByRole('button',{name:'renamed',exact:true})).toBeVisible();
  expect(submitted).toEqual({name:'renamed'});
  await expect(page.getByLabel('lr',{exact:true})).toHaveValue('2e-3');
  expect(preset.parameters.training.lr).toBe(.001);
  const downloaded=page.waitForEvent('download');
  await page.locator('.preset.selected').getByTitle('导出 JSON',{exact:true}).click();
  expect((await downloaded).suggestedFilename()).toBe('renamed.json');
  await open();
  await expect(page.getByRole('button',{name:'重命名参数组 renamed',exact:true})).toBeVisible();
});
