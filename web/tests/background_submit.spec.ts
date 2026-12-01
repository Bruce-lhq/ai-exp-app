import {test,expect} from '@playwright/test';

test('slow submissions capture independent drafts, keep editing enabled, and preserve click order',async({page})=>{
 let release!:()=>void;const slow=new Promise<void>(r=>release=r);const submitted:any[]=[];
 let releaseValidation!:()=>void;const slowValidation=new Promise<void>(r=>releaseValidation=r);let validations=0;
 await page.route('**/api/**',async route=>{
  const path=new URL(route.request().url()).pathname;let body:any=[];
  if(path==='/api/projects')body=[{id:'p',name:'Project',is_default:true}];
  if(path.endsWith('/schema'))body={fields:[{key:'lr',kind:'number',default:.001,has_default:true}]};
  if(path.endsWith('/editor-initial'))body={training:{lr:.001},runtime:{gpu_count:1}};
  if(path.endsWith('/parameter-display'))body={};
  if(path.endsWith('/parameters/validate')){validations++;if(validations===1)await slowValidation;body={parameters:route.request().postDataJSON().parameters,errors:[],warnings:[]};}
  if(path==='/api/queue')body={runs:[]};
  if(path==='/api/runs'&&route.request().method()==='POST'){
   const value=route.request().postDataJSON();submitted.push(value);
   if(submitted.length===1)await slow;
   body={id:value.run_id};
  }
  await route.fulfill({json:body});
 });
 await page.goto('/');await page.getByRole('button',{name:'预训练',exact:true}).click();await page.getByRole('button',{name:'配置实验',exact:true}).click();
 await page.getByPlaceholder('实验名称').fill('first');
 await page.getByRole('button',{name:'加入队列',exact:true}).click();
 await expect.poll(()=>validations).toBe(1);
 await expect(page.locator('.loading-overlay')).toHaveCount(0);
 await expect(page.getByRole('button',{name:'启动实验',exact:true})).toBeEnabled();
 // Same pending draft must not create a second request.
 await page.getByRole('button',{name:'加入队列',exact:true}).click();
 await page.getByPlaceholder('实验名称').fill('second');await page.getByLabel('lr',{exact:true}).fill('0.002');
 await page.getByRole('button',{name:'启动实验',exact:true}).click();
 await expect(page.getByLabel('lr',{exact:true})).toHaveValue('2e-3');
 await expect(page.getByRole('button',{name:'加入队列',exact:true})).toBeEnabled();
 expect(submitted).toHaveLength(0);
 await expect(page.getByLabel('实验提交状态')).toContainText('2 个处理中');
 releaseValidation();await expect.poll(()=>submitted.length).toBe(1);
 expect(submitted[0].parameters.training.lr).toBe(.001);
 release();await expect.poll(()=>submitted.length).toBe(2);
 expect(submitted[1].parameters.training.lr).toBe(.002);expect(submitted[1].display_name).toBe('second');
 expect(submitted[1].mode).toBe('start');expect(submitted[0].mode).toBe('queue');
 expect(submitted[0].request_id).not.toBe(submitted[1].request_id);
 await expect(page.getByLabel('实验提交状态')).toHaveCount(0);
 await expect(page.getByPlaceholder('实验名称')).toHaveValue('second');
 await expect(page.getByLabel('lr',{exact:true})).toHaveValue('2e-3');
});

test('failed submission retries the frozen payload with the same id after reload',async({page})=>{
 const requests:any[]=[];let attempts=0;
 await page.route('**/api/**',async route=>{
  const path=new URL(route.request().url()).pathname;let body:any=[];
  if(path==='/api/queue')body={runs:[]};
  if(path.endsWith('/parameters/validate'))throw Error('Already validated payload must remain frozen');
  if(path==='/api/runs'&&route.request().method()==='POST'){
   requests.push(route.request().postDataJSON());attempts++;
   if(attempts===1){await route.fulfill({status:502,json:{detail:'connection lost'}});return;}
   body={};
  }
  await route.fulfill({json:body});
 });
 await page.addInitScript(()=>{
  if(localStorage.getItem('seeded'))return;localStorage.setItem('seeded','true');
  const parameters={training:{lr:.003},runtime:{gpu_count:1}};
  localStorage.setItem('experiment.submissions.v1',JSON.stringify([{id:'stable-id',state:'submitting',validated:parameters,
   draft:{project_id:'p',display_name:'saved',mode:'queue',parameters,code:{kind:'working_tree',ref:null}}}]));
 });
 await page.goto('/');await expect(page.getByLabel('实验提交状态')).toContainText('1 个需检查');
 await page.getByLabel('实验提交状态').locator('summary').click();
 await page.getByRole('button',{name:'重试提交 saved',exact:true}).click();
 await expect(page.getByLabel('实验提交状态')).toHaveCount(0);
 expect(requests).toHaveLength(2);expect(requests[0]).toEqual(requests[1]);expect(requests[1].request_id).toBe('stable-id');
});
