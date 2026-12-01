import { expect, test } from '@playwright/test';
for (const phone of [false,true]) test(`only differing selected hyperparameters are offered on ${phone?'phone':'desktop'}`,async({page})=>{
  if(phone)await page.setViewportSize({width:390,height:844});
  await page.addInitScript(()=>localStorage.setItem('analysis.ids',JSON.stringify(['a','b'])));
  const history=[
    {id:'a',name:'experiment-a',parameters:{training:{lr:.001,seed:1,layers:[1,2],channels:128,optional:0}},parameter_labels:{seed:'随机种子'}},
    {id:'b',name:'experiment-b',parameters:{training:{lr:.001,seed:2,layers:[1,2],channels:128}}},
    {id:'c',name:'unselected',parameters:{training:{lr:.1,seed:3,channels:512,unselected_only:9}}},
  ];
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;let body:any=[];
    if(path==='/api/settings/local')body={configured:true};
    if(path==='/api/queue')body={runs:[]};
    if(path==='/api/history')body=history;
    if(path==='/api/templates')body=[{id:'default',name:'默认模板',columns:[{id:'name',kind:'name',title:'实验'},{id:'lr',kind:'parameter',field:'lr',title:'学习率'}]}];
    if(path==='/api/analysis/table')body={headers:route.request().postDataJSON().columns.map((c:any)=>c.title),rows:[],warnings:[]};
    if(path==='/api/analysis/series')body={series:[],warnings:[],metrics:['val_ppl']};
    await route.fulfill({json:body});
  });
  await page.goto('/');await page.locator('nav').getByRole('button',{name:'画图与列表',exact:true}).click();
  await page.getByRole('tab',{name:'列表',exact:true}).click();await page.getByRole('button',{name:'编辑列与模板',exact:true}).click();
  const choices=page.getByRole('combobox',{name:'选择超参数列',exact:true});
  await expect(choices.locator('option')).toHaveText(['请选择','随机种子','optional']);
  await expect(page.getByRole('columnheader',{name:'学习率',exact:true})).toBeVisible();
  await choices.selectOption('seed');await expect(page.getByRole('button',{name:'添加',exact:true})).toBeEnabled();
  await page.locator('.history-picker summary').click();
  await page.locator('.history-picker label').filter({hasText:'experiment-b'}).getByRole('checkbox').uncheck();
  await expect(choices.locator('option')).toHaveText(['请选择']);await expect(choices).toHaveValue('');
  await expect(page.getByRole('button',{name:'添加',exact:true})).toBeDisabled();
  await page.locator('.history-picker label').filter({hasText:'unselected'}).getByRole('checkbox').check();
  await expect(choices.locator('option')).toHaveText(['请选择','lr','随机种子','layers','channels','optional','unselected_only']);
});
