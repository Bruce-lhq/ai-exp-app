import {test, expect} from '@playwright/test';

test('selected history exports one archive request including every checked identity', async ({page}) => {
  const exports:string[]=[];
  await page.route('**/api/**',async route=>{
    const url=new URL(route.request().url());let body:any=[];
    if(url.pathname==='/api/settings/local')body={configured:true};
    if(url.pathname==='/api/queue')body={runs:[]};
    if(url.pathname==='/api/history')body=['a','b','c'].map(id=>({id,name:`experiment-${id}`,status:'completed',source:{kind:'local'},parameters:{}}));
    if(url.pathname==='/api/history/storage')body={loading:false};
    if(url.pathname==='/api/history/export'){
      exports.push(url.toString());
      await route.fulfill({status:200,contentType:'application/zip',headers:{'Content-Disposition':'attachment; filename="experiments.zip"'},body:Buffer.from('test zip response')});return;
    }
    await route.fulfill({json:body});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'历史管理',exact:true}).click();
  await page.getByRole('button',{name:'全选历史',exact:true}).click();
  const download=page.waitForEvent('download');
  await page.getByRole('button',{name:'导出所选 (3)',exact:true}).click();
  expect((await download).suggestedFilename()).toBe('experiments.zip');
  expect(exports).toHaveLength(1);
  expect(new URL(exports[0]).searchParams.getAll('ids')).toEqual(['a','b','c']);
  await expect(page.getByRole('heading',{name:'历史管理',exact:true})).toBeVisible();
});
