import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {chromium, expect} from '@playwright/test';

const base='http://127.0.0.1:5174';
const {email,password,out}=JSON.parse(process.env.SELECTED_JOB_FIXTURE??'{}');
assert.ok(email&&password&&out);
const browser=await chromium.launch({headless:true,
  executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
try {
  const page=await browser.newPage({viewport:{width:1440,height:1000}});
  const errors:string[]=[];
  const cases:string[]=[];
  page.on('pageerror',error=>errors.push(error.message));
  page.on('dialog',dialog=>void dialog.accept());

  async function call(path:string,body?:object){
    const response=body?await page.request.post(base+path,{data:body,
      headers:{Origin:base,'Idempotency-Key':randomUUID()}}):await page.request.get(base+path);
    assert.ok(response.ok(),`${response.status()} ${path}: ${await response.text()}`);
    return response.json();
  }
  await call('/api/auth/sign-in/email',{email,password});
  const goals='/api/career-goals/';
  const goal=await call(goals,{message:'准备 AI 应用岗位',request:'save_jd',
    conditions:{direction:'AI 应用开发'}});
  const path=goals+goal.id;
  const material=await call(path+'/materials/sources',{expected_version:1,expected_revision:0,
    name:'合成简历.md',format:'markdown',text:'我用 Python 实现了调用第三方服务的接口，并写了超时恢复测试。'});
  const draft=await call(path+'/materials/resume-imports',{expected_version:1,
    expected_revision:material.material_revision,source_ids:[material.source_id]});
  const job=await call(path+'/jobs/manual',{expected_version:1,company:'合成公司',
    title:'AI 应用实习',cities:['上海'],jd_text:'负责 Python Agent 工具调用和数据库接口。'});
  await expect.poll(async ()=>(await call(path)).status,{timeout:20_000}).toBe('WAITING_FOR_TOOL');
  await page.goto(base+'/?shell=desktop&goal='+goal.id);

  const openResearch=()=>page.getByRole('navigation',{name:'主导航'}).locator('button[title="岗位研究"]').click();
  const research=page.getByTestId('research-pane');
  const primary=page.getByTestId('workbench-next-action');
  const plan=page.getByTestId('pipeline-plan-text');
  await openResearch();
  const card=research.locator('.job-card').filter({hasText:'AI 应用实习'});
  await expect(card).toBeVisible();
  const acknowledgement=card.getByRole('checkbox',{name:/我知悉/});
  if(await acknowledgement.count())await acknowledgement.check();
  await card.getByRole('button',{name:'选择该岗位'}).click();
  await expect(page.getByTestId('selected-job-next')).toBeVisible();
  const selected=await call(path+'/jobs');
  assert.equal(selected.selected.snapshot_id,job.snapshot_id);

  async function finishPreparation(goalPath:string,expectedDraft:string|null,expectedSnapshot:string|null){
    await expect(primary).toHaveText('开始这场',{timeout:25_000});
    await expect(plan).toBeVisible();
    const prep=await call(goalPath+'/interview-preparations/current');
    assert.equal(prep.status,'WAITING_FOR_USER');
    assert.equal(prep.plan.selection?.snapshot_id??null,expectedSnapshot);
    assert.equal(prep.plan.draft?.id??null,expectedDraft);
    assert.equal(prep.draft_id,expectedDraft);
    assert.equal(prep.session_id,null);
    await primary.click();
    await expect(page.getByTestId('interview-question')).toBeVisible({timeout:30_000});
    const ready=await call(goalPath+'/interview-preparations/current');
    assert.equal(ready.status,'SUCCEEDED');
    assert.equal(ready.id,prep.id);
    const session=await call(goalPath+'/interviews/'+ready.session_id);
    assert.equal(session.target.snapshot_id??null,expectedSnapshot);
    assert.equal(session.draft_id,expectedDraft);
    assert.equal(Boolean(session.resume_evidence?.length),Boolean(expectedDraft));
    await page.getByTestId('interview-stop').click();
    await expect(page.getByTestId('interview-review')).toBeVisible();
    return prep;
  }

  await page.getByTestId('selected-job-prepare').click();
  const bound=await finishPreparation(path,draft.draft_id,job.snapshot_id);
  assert.equal(bound.plan.draft.version,draft.version);
  assert.equal(bound.use_resume,true);
  cases.push('selected_position_and_bound_resume');
  console.log('PASS selected position and bound resume');

  await openResearch();
  await page.getByTestId('selected-job-prepare-no-resume').click();
  const without=await finishPreparation(path,null,job.snapshot_id);
  assert.equal(without.use_resume,false);
  cases.push('same_position_explicitly_without_resume');
  console.log('PASS same position explicitly without resume');

  await openResearch();
  await page.getByTestId('selected-job-open-materials').click();
  await expect(page.getByTestId('materials-goal')).toHaveText('AI 应用实习');
  await page.getByTestId('resume-import').click();
  await expect(page.getByTestId('draft-version-2')).toBeAttached();
  const versionTwo=(await call(path+'/materials')).drafts.find((item:{version:number})=>item.version===2);
  assert.ok(versionTwo);
  await page.getByTestId('draft-next-interview').click();
  const selectedDraft=await finishPreparation(path,versionTwo.id,job.snapshot_id);
  assert.equal(selectedDraft.plan.draft.version,2);
  const position=selected.items.find((item:{snapshot_id:string})=>item.snapshot_id===job.snapshot_id).position_id;
  const binding=await call(path+'/positions/'+position+'/binding');
  assert.equal(binding.active.resume_draft_id,draft.draft_id);
  cases.push('choose_new_resume_for_this_session_without_rebinding');
  console.log('PASS choose this resume version without rebinding');

  const pasted=await call(goals,{request:'save_jd',message:'准备已有 JD 的第二个目标',
    jd_text:'使用 Python、FastAPI 开发 AI 应用，负责 Agent 工具调用。',
    conditions:{direction:'AI 应用开发'}});
  const pastedPath=goals+pasted.id;
  await expect.poll(async ()=>(await call(pastedPath)).status,{timeout:20_000}).toBe('WAITING_FOR_TOOL');
  await page.goto(base+'/?shell=desktop&goal='+pasted.id);
  await page.getByTestId('pipeline-quick-prep').click();
  const direct=await finishPreparation(pastedPath,null,null);
  assert.equal(direct.plan.target.kind,'user_jd');
  assert.equal((await call(pastedPath+'/interviews')).items.length,1);
  assert.equal((await call(path+'/interviews')).items.length,3);
  cases.push('existing_jd_direct_preparation');
  assert.deepEqual(errors,[]);
  await writeFile(join(out,'result.json'),JSON.stringify({cases,pageErrors:errors},null,2));
  console.log('PASS bound resume, explicit opt-out, materials version handoff, and direct JD');
} finally {
  await browser.close();
}
