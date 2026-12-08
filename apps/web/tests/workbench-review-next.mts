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
try{
  const page=await browser.newPage({viewport:{width:1440,height:1000}});
  const errors:string[]=[];
  page.on('pageerror',error=>errors.push(error.message));
  async function call(path:string,body?:object){
    const response=body?await page.request.post(base+path,{data:body,
      headers:{Origin:base,'Idempotency-Key':randomUUID()}}):await page.request.get(base+path);
    assert.ok(response.ok(),`${response.status()} ${path}: ${await response.text()}`);
    return response.json();
  }
  await call('/api/auth/sign-in/email',{email,password});
  const goal=await call('/api/career-goals/',{message:'准备 Java 实习',request:'save_jd',
    conditions:{direction:'Java 后端'}});
  const path='/api/career-goals/'+goal.id;
  const material=await call(path+'/materials/sources',{expected_version:1,expected_revision:0,
    name:'合成简历.md',format:'markdown',text:'我实现了订单服务的接口和并发测试。'});
  const draft=await call(path+'/materials/resume-imports',{expected_version:1,
    expected_revision:material.material_revision,source_ids:[material.source_id]});
  const job=await call(path+'/jobs/manual',{expected_version:1,company:'合成公司',
    title:'Java 后端开发实习',cities:['上海'],jd_text:'负责 Java 订单服务和并发测试。'});
  await call(path+'/selection',{expected_version:1,run_id:job.runs[0].id,
    snapshot_id:job.snapshot_id,acknowledge_unknown:true});
  await expect.poll(async ()=>(await call(path)).status,{timeout:20_000}).toBe('WAITING_FOR_TOOL');
  const interview=await call(path+'/interviews',{expected_version:1,role:'java-backend',max_questions:1,
    allow_project_questions:false});
  await page.goto(base+'/?shell=desktop&goal='+goal.id+'&interview='+interview.id);
  await expect(page.getByTestId('interview-question')).toBeVisible({timeout:25_000});
  await page.locator('#interview-answer').fill('不知道，只加volatile。');
  await page.getByTestId('answer-submit').click();
  await expect(page.getByTestId('interview-review')).toBeVisible({timeout:25_000});
  const completed=await call(path+'/interviews/'+interview.id);
  const [retest]=completed.report.retest;
  assert.ok(retest);
  const changed=await call(path+'/messages',{expected_version:1,message:'改练 AI 岗',
    jd_text:'新的岗位需要用 Python 开发 Agent。',conditions:{direction:'AI 应用开发'}});
  assert.equal(changed.version,2);
  await page.goto(base+'/?shell=desktop&goal='+goal.id+'&interview='+interview.id);

  const action=page.getByTestId('review-to-applications');
  await expect(action).toHaveText('按本场岗位准备申请');
  await action.click();
  const detail=page.getByRole('region',{name:'投递详情'});
  await expect(detail.getByRole('heading',{name:'合成公司 · Java 后端开发实习'})).toBeVisible();
  await expect(detail).toBeFocused();
  await expect(detail).toContainText('草稿');
  const list=await call(path+'/applications');
  assert.equal(list.items.length,1);
  const application=await call(path+'/applications/'+list.items[0].id);
  assert.equal(application.package.target.snapshot_id,job.snapshot_id);
  assert.equal(application.package.material.id,draft.draft_id);
  assert.equal(application.package.source_session_id,interview.id);
  assert.equal(application.status,'DRAFT');
  assert.deepEqual(application.events,[]);
  await page.getByTestId('application-source-review').click();
  await expect(page.getByTestId('interview-review')).toBeVisible();
  await action.click();
  await expect(detail).toBeVisible();
  assert.equal((await call(path+'/applications')).items.length,1);

  await page.getByTestId('application-source-review').click();
  await page.getByTestId('review-start-retest-'+retest.observation_id).click();
  await expect(page.getByTestId('interview-question')).toHaveText(retest.question,{timeout:25_000});
  await page.waitForURL(url=>Boolean(url.searchParams.get('interview'))&&url.searchParams.get('interview')!==interview.id);
  const focusedId=new URL(page.url()).searchParams.get('interview');
  assert.notEqual(focusedId,interview.id);
  const focused=await call(path+'/interviews/'+focusedId);
  assert.equal(focused.target.snapshot_id,job.snapshot_id);
  assert.equal(focused.policy.role,'java-backend');
  assert.equal(focused.draft_id,null);
  assert.equal(focused.run.model_requests,0);
  const [first]=focused.events.filter((event:{kind:string})=>event.kind==='question');
  assert.equal(first.payload.focus.source_answer_id,retest.answer_id);
  assert.equal(first.payload.focus.source_draft_id,draft.draft_id);
  assert.deepEqual(errors,[]);
  await writeFile(join(out,'result.json'),JSON.stringify({
    historicalTargetPreserved:true,draftOnly:true,applicationCount:list.items.length,
    retestSourcePinned:true,retestModelRequests:0,pageErrors:errors,
  },null,2));
  console.log('PASS historical review to draft, back to source, and exact retest in a new session');
}finally{
  await browser.close();
}
