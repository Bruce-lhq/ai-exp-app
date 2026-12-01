import { expect, test, type Page } from '@playwright/test';

async function openParameters(page: Page) {
  const fields = [
    {key:'backbone',kind:'string',default:'example',has_default:true,choices:['example','other']},
    {key:'num_layers',kind:'integer',default:2,has_default:true},
    {key:'width',kind:'integer',default:2048,has_default:true,group:'model',layerwise:{
      length_field:'num_layers',element_type:'integer',discriminator:'backbone',
      backbones:['example'],length_defaults:{example:6,other:4}}},
  ];
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;let body:any=[];
    if(path==='/api/settings/local')body={configured:true};
    if(path==='/api/connection')body={connected:true};
    if(path==='/api/queue')body={runs:[],paused:false,revision:0};
    if(path==='/api/projects')body=[{id:'p',name:'demo',is_default:true}];
    if(path.endsWith('/schema'))body={fields};
    if(path.endsWith('/editor-initial'))body={training:{backbone:'example',num_layers:2,width:2048},runtime:{gpu_count:1}};
    if(path.endsWith('/parameter-display'))body={aliases:{width:'隐藏宽度'}};
    if(path.endsWith('/inspect'))body={};
    if(path.endsWith('/parameters/validate'))body={parameters:route.request().postDataJSON().parameters,errors:[],warnings:[]};
    await route.fulfill({json:body});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'配置实验',exact:true}).click();
}

test('list badge sits next to alias, explains scalar input, follows backbone and resolved length',async({page})=>{
  await openParameters(page);
  const badge=page.getByRole('button',{name:'width 支持列表',exact:true});
  await expect(badge).toBeVisible();
  await expect(page.getByLabel('width',{exact:true})).toHaveValue('2.048K');
  await expect(page.locator('.parameter-title').filter({has:badge})).toContainText('隐藏宽度');
  await expect(page.getByRole('button',{name:'num_layers 支持列表'})).toHaveCount(0);
  await badge.hover();
  await expect(page.getByRole('tooltip')).toHaveText('支持单值或逐层列表；单值应用于全部层，列表长度须为 L（当前 2）。');
  const tipBounds=await page.getByRole('tooltip').boundingBox();
  const panelBounds=await badge.locator('xpath=ancestor::section[1]').boundingBox();
  expect(tipBounds!.y).toBeGreaterThanOrEqual(panelBounds!.y);
  expect(tipBounds!.y+tipBounds!.height).toBeLessThanOrEqual(panelBounds!.y+panelBounds!.height);
  await page.screenshot({path:'/tmp/aiexp-list-badge-desktop.png'});
  await page.keyboard.press('Escape');
  await expect(page.getByRole('tooltip')).toHaveCount(0);
  await badge.focus();
  await expect(page.getByRole('tooltip')).toBeVisible();
  await page.getByLabel('num_layers',{exact:true}).fill('0');
  await expect(page.getByRole('tooltip')).toHaveCount(0);
  await badge.click();
  await expect(page.getByRole('tooltip')).toContainText('当前 6');
  await page.getByLabel('backbone',{exact:true}).hover();
  await page.getByLabel('backbone',{exact:true}).selectOption('other');
  await expect(badge).toHaveCount(0);
  await page.getByLabel('backbone',{exact:true}).selectOption('example');
  await expect(badge).toBeVisible();
  await expect(page.getByRole('tooltip')).toHaveCount(0);
});

test.describe('touch and dark mode',()=>{
  test.use({hasTouch:true,isMobile:true,viewport:{width:390,height:844}});
  test('tap opens the hint, tap outside dismisses, without changing scalar value',async({page})=>{
    await openParameters(page);
    await page.evaluate(()=>document.documentElement.dataset.theme='dark');
    const badge=page.getByRole('button',{name:'width 支持列表',exact:true});
    await badge.tap();
    const tooltip=page.getByRole('tooltip');
    await expect(tooltip).toBeVisible();
    const bounds=await tooltip.boundingBox();
    expect(bounds!.x).toBeGreaterThanOrEqual(0);
    expect(bounds!.x+bounds!.width).toBeLessThanOrEqual(390);
    await expect(badge).toHaveCSS('background-color','rgb(38, 59, 92)');
    await page.screenshot({path:'/tmp/aiexp-list-badge-mobile-dark.png'});
    await page.getByLabel('num_layers',{exact:true}).tap();
    await expect(tooltip).toHaveCount(0);
    await expect(page.getByLabel('width',{exact:true})).toHaveValue('2.048K');
  });
});
