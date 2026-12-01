import {expect,test} from '@playwright/test';

for(const mobile of [false,true])test(`nested attractor dimensions round-trip and validate locally (${mobile?'mobile':'desktop'})`,async({page})=>{
  if(mobile)await page.setViewportSize({width:390,height:844});
  const fields=[
    {key:'layers',kind:'integer',has_default:true,default:2},
    {key:'count',kind:'integer',has_default:true,default:2,layerwise:{length_field:'layers',element_type:'integer'}},
    {key:'dimension',kind:'integer',has_default:true,default:64,layerwise:{length_field:'layers',element_type:'integer',attractor_count_field:'count'}},
    {key:'permutation',kind:'string',has_default:true,default:'off',choices:['off','shared','nonshared']},
  ];
  const preview={version:1,parameter_count:['sum_layers',['param','layers'],['sum_groups',['layer','count'],['attractor','dimension'],['*',['attractor','dimension'],['group_size']]]],
    derived:{dimension:{when:true,layers:['param','layers'],value:['attractor_values',['layer','count'],['attractor','dimension']]}}};
  const initial={training:{layers:2,count:2,dimension:[[64,128],[256]],permutation:'off'},runtime:{gpu_count:1}};
  let saved:any,schemaCalls=0;
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;let body:any=[];
    if(path==='/api/settings/local')body={configured:true};
    if(path==='/api/connection')body={connected:true};
    if(path==='/api/queue')body={runs:[],paused:false,revision:0};
    if(path==='/api/projects')body=[{id:'p',name:'demo',is_default:true}];
    if(path.endsWith('/schema')){body={fields,preview};schemaCalls++;}
    if(path.endsWith('/editor-initial'))body=initial;
    if(path.endsWith('/parameter-display')||path.endsWith('/inspect'))body={};
    if(path.endsWith('/presets'))body=[{id:'one',name:'mixed',parameters:saved||initial}];
    if(path.endsWith('/parameters/validate'))body={parameters:route.request().postDataJSON().parameters,errors:[],warnings:[]};
    if(path.endsWith('/presets/one')&&route.request().method()==='PUT'){
      saved=route.request().postDataJSON().parameters;body={id:'one',name:'mixed',parameters:saved};
    }
    await route.fulfill({json:body});
  });
  await page.goto('/');await page.getByRole('button',{name:'配置实验',exact:true}).click();
  await page.getByRole('button',{name:'mixed',exact:true}).click();
  const dimension=page.getByLabel('dimension',{exact:true});
  await expect(dimension).toHaveValue('[[64, 128], [256]]');
  const calls=schemaCalls;
  await dimension.fill('[64,128]');
  await expect(page.getByLabel('当前配置参数量')).toContainText('384');
  await expect(page.getByLabel('dimension 实际值')).toHaveText('实际值：[64,128]');
  await dimension.fill('[["2K",128],[256]]');
  await page.getByLabel('permutation',{exact:true}).selectOption('nonshared');
  await page.getByRole('button',{name:'保存到当前参数组',exact:true}).click();
  await expect.poll(()=>saved?.training.dimension).toEqual([[2000,128],[256]]);
  expect(saved.training.permutation).toBe('nonshared');
  await page.getByLabel('count',{exact:true}).fill('3');
  await expect(page.getByText('第 1 层列表长度必须为 1 或 K=3',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'保存到当前参数组',exact:true})).toBeDisabled();
  await dimension.fill('[[64],[128]]');
  await expect(page.getByRole('button',{name:'保存到当前参数组',exact:true})).toBeEnabled();
  const badge=page.getByRole('button',{name:'dimension 支持列表',exact:true});
  await badge.click();
  await expect(page.getByRole('tooltip')).toContainText('L=K 时优先 K');
  expect(schemaCalls).toBe(calls);
});
