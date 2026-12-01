import {expect, test} from '@playwright/test';

for (const mobile of [false, true]) test(`queued edit preserves snapshot, draft and order (${mobile?'phone':'desktop'})`, async ({page}) => {
  if(mobile) await page.setViewportSize({width:390,height:844});
  let order=['a','b','c'], revision=1, saved:any;
  const schema={fields:[{key:'lr',kind:'number',default:.1,has_default:true}]};
  const rows:any=Object.fromEntries(order.map(id=>[id,{id,display_name:`task-${id}`,status:'queued',project_id:'p',project_name:'Pinned project',schema,snapshot:{id:'frozen-snapshot'},code:{ref:'old-commit'},parameters:{training:{lr:.2},runtime:{gpu_count:1}}}]));
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname, method=route.request().method(); let body:any=[];
    if(path==='/api/settings/local')body={configured:true};
    if(path==='/api/connection')body={connected:true};
    if(path==='/api/queue')body={runs:order.map(id=>rows[id]),paused:true,revision};
    if(path==='/api/queue/order'){order=route.request().postDataJSON().run_ids;revision++;body={ok:true};}
    if(path==='/api/projects')body=[{id:'p',name:'Current project',is_default:true}];
    if(path.endsWith('/schema'))body=schema;
    if(path.endsWith('/editor-initial'))body={training:{lr:.3},runtime:{gpu_count:1}};
    if(path.endsWith('/parameter-display')||path.endsWith('/inspect'))body={};
    if(path==='/api/analysis/series')body={series:[],metrics:['val_ppl'],warnings:[]};
    if(path.startsWith('/api/queue/')&&path.includes('/edit')){
      const row=rows[path.split('/')[3]], data=route.request().postDataJSON();
      if(method==='DELETE'){delete row.edit;body=row;}
      else if(path.endsWith('/save')){
        expect(data.revision).toBe(row.edit.revision);
        saved=data;row.display_name=data.draft.display_name;row.parameters=data.draft.parameters;delete row.edit;body=row;
      }else if(method==='PATCH'){
        expect(data.revision).toBe(row.edit.revision);
        row.edit.draft=data.draft;row.edit.revision++;body={revision:row.edit.revision};
      }else{
        row.edit ||= {owner:data.owner,token:'token',revision:0,draft:{display_name:row.display_name,parameters:structuredClone(row.parameters),inputs:{}}};body=row;
      }
    }
    await route.fulfill({json:body});
  });
  await page.goto('/');
  const queueRows=page.locator('.queue-row');
  await expect(queueRows).toHaveCount(3);
  await expect(queueRows.nth(2).getByRole('button',{name:'移到末位',exact:true})).toHaveCount(0);
  await queueRows.nth(0).getByRole('button',{name:'移到末位',exact:true}).click();
  await expect(queueRows.nth(2)).toContainText('task-a');
  await page.reload();await expect(queueRows.nth(0)).toContainText('task-b');
  await page.getByRole('button',{name:'配置实验',exact:true}).click();
  await page.getByLabel('lr',{exact:true}).fill('0.6');
  await page.getByRole('button',{name:'运行监控',exact:true}).click();
  await queueRows.filter({hasText:'task-b'}).getByRole('button',{name:'修改',exact:true}).click();
  await expect(page.getByRole('heading',{name:'编辑队列任务',exact:true})).toBeVisible();
  await expect(page.locator('select:visible').filter({has:page.locator('option[value="p"]')})).toBeDisabled();
  await expect(page.getByRole('button',{name:'启动实验',exact:true})).toBeHidden();
  await page.locator('input[aria-label="lr"]:visible').fill('0.8');
  await page.locator('input[aria-label="实验名称"]:visible').fill('renamed-b');
  await page.locator('input[aria-label="GPU 卡数"]:visible').fill('2');
  await expect.poll(()=>rows.b.edit?.draft.display_name).toBe('renamed-b');
  await page.reload();
  await expect(queueRows.filter({hasText:'task-b'})).toContainText('编辑中');
  await queueRows.filter({hasText:'task-b'}).getByRole('button',{name:'继续修改',exact:true}).click();
  await expect(page.locator('input[aria-label="lr"]:visible')).toHaveValue('0.8');
  await expect(page.locator('input[aria-label="实验名称"]:visible')).toHaveValue('renamed-b');
  await page.getByRole('button',{name:'保存修改',exact:true}).click();
  await expect(queueRows.nth(0)).toContainText('renamed-b');
  expect(saved.draft.parameters.runtime.gpu_count).toBe(2);
  expect(order).toEqual(['b','c','a']);expect(rows.b.snapshot.id).toBe('frozen-snapshot');
  // Cancel restores the original queued values and leaves the normal editor intact.
  await page.getByRole('button',{name:'配置实验',exact:true}).click();
  await page.getByLabel('lr',{exact:true}).fill('0.6');
  await page.getByRole('button',{name:'运行监控',exact:true}).click();
  await queueRows.nth(1).getByRole('button',{name:'修改',exact:true}).click();
  await page.locator('input[aria-label="lr"]:visible').fill('0.9');
  await page.getByRole('button',{name:'取消修改',exact:true}).click();
  expect(rows.c.parameters.training.lr).toBe(.2);
  await page.getByRole('button',{name:'配置实验',exact:true}).click();
  await expect(page.getByLabel('lr',{exact:true})).toHaveValue('0.6');
  rows.a.edit={owner:'another-device',token:'foreign',revision:0,draft:{display_name:'other draft',parameters:rows.a.parameters}};
  await page.getByRole('button',{name:'运行监控',exact:true}).click();
  const foreign=queueRows.filter({hasText:'task-a'});
  await expect(foreign.getByRole('button',{name:'继续修改',exact:true})).toBeDisabled();
  page.once('dialog',dialog=>dialog.accept());
  await foreign.getByRole('button',{name:'取消修改',exact:true}).click();
  await expect(foreign.getByRole('button',{name:'修改',exact:true})).toBeEnabled();
});
