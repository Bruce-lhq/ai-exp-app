import { expect, test } from '@playwright/test';

test('shared projection checkboxes support legacy bools, partial selection and the linear graph', async ({ page }) => {
  let initial: any = true;
  const formula = 'f_l=W3[SiLU(W1 φ)⊙(W2 φ)] ｜ f_l=Wf φ';
  const fields = [
    {key:'ca_manifold_f_mode',kind:'string',choices:['linear','swiglu'],default:'linear',has_default:true},
    {key:'ca_f_shared',kind:'string',default:'all',has_default:true,help:formula,
      multi_select:{options:['W1','W2','W3'],single:{field:'ca_manifold_f_mode',value:'linear',label:'Wf'}}},
  ];
  let saved: any;
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    let body: any = [];
    if (path === '/api/settings/local') body={configured:true};
    if (path === '/api/projects') body=[{id:'p',name:'demo',is_default:true}];
    if (path.endsWith('/schema')) body={fields};
    if (path.endsWith('/editor-initial')) body={training:{ca_manifold_f_mode:'swiglu',ca_f_shared:initial},runtime:{gpu_count:1}};
    if (path.endsWith('/parameter-display') || path.endsWith('/inspect')) body={};
    if (path.endsWith('/parameters/validate')) body={parameters:route.request().postDataJSON().parameters,errors:[],warnings:[]};
    if (path.endsWith('/presets') && route.request().method()==='POST') {saved=route.request().postDataJSON();body={id:'saved',...saved};}
    if (path === '/api/connection') body={connected:true};
    if (path === '/api/queue') body={runs:[],paused:false,revision:0};
    await route.fulfill({json:body});
  });
  async function open() {
    await page.goto('/');
    await page.getByRole('button',{name:'配置实验',exact:true}).click();
    await expect(page.getByLabel('ca_f_shared W1')).toBeVisible();
  }
  await open();
  for (const name of ['W1','W2','W3']) await expect(page.getByLabel(`ca_f_shared ${name}`)).toBeChecked();
  await expect(page.getByText(formula,{exact:true})).toBeVisible();
  await page.getByLabel('ca_f_shared W2').uncheck();
  page.once('dialog', dialog => dialog.accept('partial'));
  await page.getByRole('button',{name:'另存为新参数组',exact:true}).click();
  await expect.poll(()=>saved?.parameters.training.ca_f_shared).toBe('W1,W3');
  await page.getByLabel('ca_manifold_f_mode',{exact:true}).selectOption('linear');
  await expect(page.getByLabel('ca_f_shared Wf')).toBeChecked();
  await expect(page.getByLabel('ca_f_shared W1')).toHaveCount(0);
  await page.getByLabel('ca_f_shared Wf').uncheck();
  await page.getByLabel('ca_manifold_f_mode',{exact:true}).selectOption('swiglu');
  for (const name of ['W1','W2','W3']) await expect(page.getByLabel(`ca_f_shared ${name}`)).not.toBeChecked();
  initial=false;
  await open();
  for (const name of ['W1','W2','W3']) await expect(page.getByLabel(`ca_f_shared ${name}`)).not.toBeChecked();
});

test('per-block hides middle and resets an existing middle selection with a notification', async ({ page }) => {
  const fields=[
    {key:'ca_application',kind:'string',default:'per_step',has_default:true,choices:['per_step','per_block']},
    {key:'ca_position',kind:'string',default:'last',has_default:true,choices:['first','middle','last','in-ffn'],
      choices_when:{field:'ca_application',cases:{per_block:['first','last']}}},
  ];
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    let body:any=[];
    if(path==='/api/settings/local')body={configured:true};
    if(path==='/api/projects')body=[{id:'p',name:'demo',is_default:true}];
    if(path.endsWith('/schema'))body={fields};
    if(path.endsWith('/editor-initial'))body={training:{ca_application:'per_step',ca_position:'last'},runtime:{gpu_count:1}};
    if(path.endsWith('/parameter-display')||path.endsWith('/inspect'))body={};
    if(path==='/api/connection')body={connected:true};
    if(path==='/api/queue')body={runs:[],paused:false,revision:0};
    await route.fulfill({json:body});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'配置实验',exact:true}).click();
  const position=page.getByLabel('ca_position',{exact:true});
  await position.selectOption('middle');
  await page.getByLabel('ca_application',{exact:true}).selectOption('per_block');
  await expect(position).toHaveValue('last');
  await expect(position.locator('option')).toHaveText(['first','last']);
  await expect(page.getByText('ca_position 已自动切换为 last',{exact:true})).toBeVisible();
  await page.getByLabel('ca_application',{exact:true}).selectOption('per_step');
  await expect(position.locator('option')).toHaveText(['first','middle','last','in-ffn']);
  await expect(position).toHaveValue('last');
  await position.selectOption('in-ffn');
  await page.getByLabel('ca_application',{exact:true}).selectOption('per_block');
  await expect(position).toHaveValue('last');
  await expect(position.locator('option')).toHaveText(['first','last']);
});
