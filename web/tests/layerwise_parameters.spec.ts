import { expect, test } from '@playwright/test';

test('layer lists display units, persist JSON and block invalid lengths after changing layers',async({page})=>{
  let saved:any;
  const fields=[{key:'num_layers',kind:'integer',default:2,has_default:true},
    {key:'width',kind:'integer',default:2048,has_default:true,layerwise:{length_field:'num_layers',element_type:'integer'}},
    {key:'tau',kind:'number',default:1,has_default:true,layerwise:{length_field:'num_layers',element_type:'number',allow_inf:true}}];
  const initial={training:{num_layers:2,width:[2048,4096],tau:['inf',.5]},runtime:{gpu_count:1}};
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;let body:any=[];
    if(path==='/api/settings/local')body={configured:true};
    if(path==='/api/connection')body={connected:true};
    if(path==='/api/queue')body={runs:[],paused:false,revision:0};
    if(path==='/api/projects')body=[{id:'p',name:'demo',is_default:true}];
    if(path.endsWith('/schema'))body={fields};
    if(path.endsWith('/editor-initial'))body=initial;
    if(path.endsWith('/parameter-display')||path.endsWith('/inspect'))body={};
    if(path.endsWith('/presets'))body=[{id:'one',name:'layered',parameters:saved||initial}];
    if(path.endsWith('/parameters/validate'))body={parameters:route.request().postDataJSON().parameters,errors:[],warnings:[]};
    if(path.endsWith('/presets/one')&&route.request().method()==='PUT'){
      saved=route.request().postDataJSON().parameters;body={id:'one',name:'layered',parameters:saved};
    }
    await route.fulfill({json:body});
  });
  await page.goto('/');await page.getByRole('button',{name:'配置实验',exact:true}).click();
  await page.getByRole('button',{name:'layered',exact:true}).click();
  await expect(page.getByLabel('width',{exact:true})).toHaveValue('["2.048K", "4.096K"]');
  await page.getByLabel('width',{exact:true}).fill('["3K",4096]');
  await page.getByRole('button',{name:'保存到当前参数组',exact:true}).click();
  await expect.poll(()=>saved?.training.width).toEqual([3000,4096]);
  expect(saved.training.tau).toEqual(['inf',.5]);
  await page.getByLabel('num_layers',{exact:true}).fill('3');
  await expect(page.getByText('列表长度必须为 3（num_layers），实际为 2')).toHaveCount(2);
  await expect(page.getByRole('button',{name:'保存到当前参数组',exact:true})).toBeDisabled();
  await page.getByLabel('num_layers',{exact:true}).fill('2');
  await expect(page.getByRole('button',{name:'保存到当前参数组',exact:true})).toBeEnabled();
  await page.getByLabel('width',{exact:true}).fill('[true,4096]');
  await expect(page.getByText('第 1 层：请输入数值',{exact:true})).toBeVisible();
});

test('loading a legacy scalar null infinity repairs only the editor and warns without validating normal presets',async({page})=>{
  const legacy={training:{num_layers:2,tau:null},runtime:{gpu_count:1}};
  const normal={training:{num_layers:2,tau:'inf'},runtime:{gpu_count:1}};
  const fields=[{key:'num_layers',kind:'integer',default:2,has_default:true},
    {key:'tau',kind:'number',default:'inf',has_default:true,layerwise:{length_field:'num_layers',element_type:'number',allow_inf:true}}];
  let validations=0,mutations=0;
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    let body:any=[];
    if(path==='/api/settings/local')body={configured:true};
    if(path==='/api/connection')body={connected:true};
    if(path==='/api/queue')body={runs:[],paused:false,revision:0};
    if(path==='/api/projects')body=[{id:'p',name:'demo',is_default:true}];
    if(path.endsWith('/schema'))body={fields};
    if(path.endsWith('/editor-initial'))body=normal;
    if(path.endsWith('/parameter-display')||path.endsWith('/inspect'))body={};
    if(path.endsWith('/presets'))body=[{id:'old',name:'旧参数组',parameters:legacy},{id:'new',name:'正常参数组',parameters:normal}];
    if(/\/presets\//.test(path)&&route.request().method()!=='GET')mutations++;
    if(path.endsWith('/parameters/validate')){
      validations++;
      const parameters=route.request().postDataJSON().parameters;
      expect(parameters.training.tau).toBeNull();
      body={parameters:{...parameters,training:{...parameters.training,tau:'inf'}},errors:[],
        warnings:[{field:'tau',message:'旧缓存空值已恢复为源码默认值 inf'}]};
    }
    await route.fulfill({json:body});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'配置实验',exact:true}).click();
  await page.getByRole('button',{name:'正常参数组',exact:true}).click();
  expect(validations).toBe(0);
  await page.getByRole('button',{name:'旧参数组',exact:true}).click();
  await expect(page.getByLabel('tau',{exact:true})).toHaveValue('inf');
  await expect(page.getByText('tau：旧缓存空值已恢复为源码默认值 inf',{exact:true})).toBeVisible();
  expect(validations).toBe(1);
  expect(mutations).toBe(0);
  expect(legacy.training.tau).toBeNull();
});
