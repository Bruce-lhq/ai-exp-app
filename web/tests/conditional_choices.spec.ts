import { expect, test } from '@playwright/test';

test('position restriction changes the function locally and preserves stored presets', async ({page}) => {
  const fields = [
    {key:'ca_position',kind:'string',has_default:true,default:'last',choices:['last','in-ffn']},
    {key:'ca_steps_per_llt_step',kind:'integer',has_default:true,default:1,
      choices_when:{field:'ca_position',cases:{'in-ffn':[1]}}},
    {key:'ca_manifold_f_mode',kind:'string',has_default:true,default:'swiglu',choices:['linear','swiglu'],
      choices_when:{field:'ca_position',cases:{'in-ffn':['linear']},allow_on_resume:true}},
  ];
  let presetWrites=0;
  await page.route('**/api/**',async route=>{
    const request=route.request(),path=new URL(request.url()).pathname;let body:any=[];
    if(path==='/api/settings/local')body={configured:true};
    if(path==='/api/projects')body=[{id:'p',name:'demo',is_default:true}];
    if(path.endsWith('/schema'))body={fields};
    if(path.endsWith('/editor-initial'))body={training:{ca_position:'last',ca_manifold_f_mode:'swiglu',ca_steps_per_llt_step:3},runtime:{gpu_count:2}};
    if(path.endsWith('/inspect')||path.endsWith('/parameter-display'))body={};
    if(path==='/api/connection')body={connected:true};
    if(path==='/api/queue')body={runs:[],paused:false,revision:0};
    if(path.includes('/presets')&&request.method()!=='GET')presetWrites++;
    await route.fulfill({json:body});
  });
  await page.goto('/');await page.getByRole('button',{name:'配置实验',exact:true}).click();
  const mode=page.getByLabel('ca_manifold_f_mode',{exact:true});
  await expect(mode).toHaveValue('swiglu');
  await page.getByLabel('ca_position',{exact:true}).selectOption('in-ffn');
  await expect(mode).toHaveValue('linear');
  await expect(page.getByLabel('ca_steps_per_llt_step',{exact:true})).toHaveValue('1');
  await expect(mode.locator('option')).toHaveText(['linear']);
  await page.getByLabel('ca_position',{exact:true}).selectOption('last');
  await expect(mode.locator('option')).toHaveText(['linear','swiglu']);
  await expect(page.getByLabel('ca_steps_per_llt_step',{exact:true})).toHaveValue('1');
  expect(presetWrites).toBe(0);
});


test('numeric choice values keep raw numbers while labels use K units', async ({page}) => {
 const fields=[{key:'model',kind:'string',default:'small',has_default:true,choices:['small','large']},
 {key:'channels',kind:'integer',default:2048,has_default:true,choices:[2048,4096],choices_when:{field:'model',cases:{small:[2048],large:[4096]}}}];
 await page.route('**/api/**',async route=>{const path=new URL(route.request().url()).pathname;let body:any=[];
 if(path==='/api/settings/local')body={configured:true};if(path==='/api/projects')body=[{id:'p',name:'demo',is_default:true}];
 if(path.endsWith('/schema'))body={fields};if(path.endsWith('/editor-initial'))body={training:{model:'small',channels:2048},runtime:{gpu_count:1}};
 if(path.endsWith('/inspect')||path.endsWith('/parameter-display'))body={};if(path==='/api/connection')body={connected:true};if(path==='/api/queue')body={runs:[],paused:false,revision:0};
 await route.fulfill({json:body});});
 await page.goto('/');await page.getByRole('button',{name:'配置实验',exact:true}).click();
 await expect(page.getByLabel('channels',{exact:true})).toHaveValue('2048');
 await page.getByLabel('model',{exact:true}).selectOption('large');
 await expect(page.getByLabel('channels',{exact:true})).toHaveValue('4096');
 await expect(page.getByLabel('channels',{exact:true}).locator('option')).toHaveText(['4.096K']);
});

test('adapter selector shows EVA rho only for EVA and retains its edited value', async ({page}) => {
 const fields=[{key:'use_lora',kind:'string',default:'lora',has_default:true,choices:['false','lora','pissa','eva']},
 {key:'eva_rho',kind:'number',default:1,has_default:true,constraints:{min:1},visible_when:{field:'use_lora',values:['eva']}}];
 await page.route('**/api/**',async route=>{const path=new URL(route.request().url()).pathname;let body:any=[];
 if(path==='/api/settings/local')body={configured:true};if(path==='/api/projects')body=[{id:'p',name:'demo',is_default:true}];
 if(path.endsWith('/schema'))body={fields};if(path.endsWith('/editor-initial'))body={training:{use_lora:'lora',eva_rho:1},runtime:{gpu_count:1}};
 if(path.endsWith('/inspect')||path.endsWith('/parameter-display'))body={};if(path==='/api/connection')body={connected:true};if(path==='/api/queue')body={runs:[],paused:false,revision:0};
 await route.fulfill({json:body});});
 await page.goto('/');await page.getByRole('button',{name:'配置实验',exact:true}).click();
 const mode=page.getByLabel('use_lora',{exact:true}),rho=page.getByLabel('eva_rho',{exact:true});
 await expect(mode.locator('option')).toHaveText(['false','lora','pissa','eva']);
 await expect(rho).toHaveCount(0);
 await mode.selectOption('eva');await expect(rho).toHaveValue('1');await rho.fill('2');await rho.blur();
 await mode.selectOption('pissa');await expect(rho).toHaveCount(0);
 await mode.selectOption('eva');await expect(rho).toHaveValue('2');
 await mode.selectOption('false');await expect(rho).toHaveCount(0);
});
