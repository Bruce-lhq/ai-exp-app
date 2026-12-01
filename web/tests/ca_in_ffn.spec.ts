import { expect, test } from '@playwright/test';
// Generic project-declared geometry, not a frontend architecture adapter.
const preview = {version:1,parameter_count:['*',['param','channels'],['param','num_layers']],derived:{ca_attractor_dim:{
  when:['==',['param','ca_position'],'in-ffn'],layers:['param','num_layers'],
  value:['if',['==',['param','ca_in_ffn_position'],'ffn'],['layer','ca_attractor_dim'],
    ['*',['layer','ca_attractor_dim'],['/',['layer','ffn_hidden_dim'],['param','channels']]]],
}}};
test('in-ffn dimensions and count update locally while the stored base d stays unchanged',async({page})=>{
  const fields=[
    {key:'backbone',kind:'string',has_default:true,default:'llt'},
    {key:'ca_position',kind:'string',has_default:true,default:'in-ffn',choices:['first','middle','last','in-ffn']},
    {key:'ca_in_ffn_position',kind:'string',has_default:true,default:'u',choices:['u','p','ffn'],help:'W_p(SiLU(W_g h)\\odot(W_u h))'},
    ...Object.entries({channels:512,num_layers:16,num_heads:8,ca_attractor_dim:128,ffn_hidden_dim:2048,dim_feedforward:0,ca_num_groups:1,ca_num_attractors:8,ca_d_hidden_ratio:4,num_steps:3,ca_lambda:.5,ca_tangent_alpha:0})
      .map(([key,value])=>({key,kind:'number',has_default:true,default:value})),
    ...Object.entries({ca_application:'per_step',ca_manifold_mode:'explicit',ca_manifold_f_mode:'linear',ca_f_shared:'all',parameterization:'legacy',block_mode:'full_loop'})
      .map(([key,value])=>({key,kind:'string',has_default:true,default:value})),
    {key:'tie_word_embeddings',kind:'boolean',has_default:true,default:true},
  ];
  let schemaCalls=0;
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;let body:any=[];
    if(path==='/api/settings/local')body={configured:true};
    if(path==='/api/projects')body=[{id:'p',name:'demo',is_default:true}];
    if(path.endsWith('/schema')){body={fields,preview};schemaCalls++;}
    if(path.endsWith('/editor-initial'))body={training:Object.fromEntries(fields.map(f=>[f.key,f.default])),runtime:{gpu_count:1}};
    if(path.endsWith('/inspect')||path.endsWith('/parameter-display'))body={};
    if(path==='/api/connection')body={connected:true};
    if(path==='/api/queue')body={runs:[],paused:false,revision:0};
    await route.fulfill({json:body});
  });
  await page.goto('/');await page.getByRole('button',{name:'配置实验',exact:true}).click();
  const hint=page.getByLabel('ca_attractor_dim 实际值');
  await expect(hint).toHaveText('实际值：512');
  await expect(page.getByLabel('ca_attractor_dim',{exact:true})).toHaveValue('128');
  const calls=schemaCalls;
  await page.getByLabel('ca_in_ffn_position',{exact:true}).selectOption('ffn');
  await expect(hint).toHaveText('实际值：128');
  await page.getByLabel('ca_in_ffn_position',{exact:true}).selectOption('p');
  await expect(hint).toHaveText('实际值：512');
  await expect(page.getByLabel('当前配置参数量')).not.toContainText('—');
  expect(schemaCalls).toBe(calls);
});
