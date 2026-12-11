import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {chromium, expect} from '@playwright/test';
import {browserExecutable} from './browser.mts';

const base = 'http://127.0.0.1:5174';
const {email,password,out,sourceLive=false,modelLive=false} = JSON.parse(process.env.SELECTED_JOB_FIXTURE ?? '{}');
assert.ok(email && password && out);
const browser = await chromium.launch({headless:true, executablePath: browserExecutable()});
const page = await browser.newPage({viewport:{width:1440,height:1000}});
const errors:string[] = [];
const steps:{name:string;elapsedMs:number}[] = [];
let currentStep = '';
let startedAt = performance.now();
let status = 'failed';
page.on('pageerror', error => errors.push(error.message));
page.on('dialog', dialog => void dialog.accept());

async function step(name:string, verify:()=>Promise<void>) {
  currentStep = name;
  startedAt = performance.now();
  await verify();
  steps.push({name,elapsedMs:Math.round(performance.now()-startedAt)});
}
async function request(path:string, body?:object) {
  return body ? page.request.post(base+path, {data:body,
    headers:{Origin:base,'Idempotency-Key':randomUUID()}}) : page.request.get(base+path);
}
async function api(path:string, body?:object) {
  const response = await request(path,body);
  assert.ok(response.ok(), `${response.status()} ${path}: ${await response.text()}`);
  return response.json();
}
const goals = '/api/career-goals/';
const research = page.getByTestId('research-pane');
const omni = page.getByRole('textbox',{name:'一句话交给 Agent'});
const next = page.getByTestId('workbench-next-action');
const review = page.getByTestId('interview-review');
const question = page.getByTestId('interview-question');
const answerText = '不知道，只加volatile。';
const direction = sourceLive ? '开发' : 'Java 后端';
const workTimeout = modelLive ? 90_000 : 30_000;
const evidence:Record<string,unknown> = {};
let positionTitle = '合成Java接口开发实习';
let goalPath:string, snapshotId:string, draftId:string, sessionId:string, applicationId:string;
let observationId:string, answerId:string, focusedQuestion:string;
// Written as soon as a goal is created, so a later UI wait that times out still leaves the
// ID on disk for the failure diagnostic. Null means "creation did not succeed / unknown".
let createdGoal: string | null = null;
const goalTrace = join(out, 'created-goal.json');
async function recordCreatedGoal(value: unknown) {
  const uuid = typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value) ? value : null;
  createdGoal = createdGoal ?? uuid;
  await writeFile(goalTrace, JSON.stringify({group:'workbench-full-flow',step:currentStep,goal:createdGoal},null,2));
}
try {
  await step('clarify_search_select', async () => {
    await api('/api/auth/sign-in/email',{email,password});
    await page.goto(base+'/?shell=desktop');
    // The one-sentence input is now the clickable Agent chatbot (dialog), opened from the top bar.
    await page.getByTestId('agent-bot-trigger').click();
    // OC-34R3: the first send is what creates the goal (no current goal -> POST /api/career-goals/).
    // Register the listener *before* the click so the 202 body is written to created-goal.json
    // before the 「补充求职条件」 wait — the failure this test exists for — can time out.
    const creation = page.waitForResponse(response =>
      response.request().method()==='POST' && new URL(response.url()).pathname===goals);
    await omni.fill('我想找开发实习，岗位方向还没确定。');
    await page.getByTestId('agent-omnibox-send').click();
    let createdId: string | undefined;
    try {
      const response = await creation;
      const body = response.ok() ? await response.json().catch(() => null) as {id?: unknown} | null : null;
      createdId = typeof body?.id === 'string' ? body.id : undefined;
    } catch {
      createdId = undefined; // no creation response arrived; the goal stays unknown
    }
    await recordCreatedGoal(createdId);
    await page.keyboard.press('Escape');
    await expect(next).toHaveText('补充求职条件',{timeout:20_000});
    // The direction field lives in the goal-edit form, which is closed after a goal is
    // created (CareerPanel.tsx:406). The send includes its value as conditions
    // (CareerPanel.tsx:386-404), so open the form and fill it before asking to research.
    const directionField = page.getByRole('textbox',{name:'确认方向（可选）',exact:true});
    if (!(await directionField.count())) await page.getByRole('button',{name:'调整条件'}).click();
    await directionField.fill(direction);
    // The clarify action opens the dialog and focuses the composer (CareerPanel
    // focusAgentInput), so the step only asserts that state instead of clicking the
    // top-bar trigger again (the backdrop would intercept it).
    await next.click();
    await expect(page.getByRole('dialog',{name:'求职 Agent 会话助手'})).toBeVisible();
    await expect(omni).toBeFocused();
    await omni.fill(`方向确定为${direction}，先帮我看看公开岗位。`);
    // The goal already exists, so this send goes to POST /api/career-goals/{id}/messages.
    // No creation listener here: the goal is still the URL the page selects, not the response.
    await page.getByTestId('agent-omnibox-send').click();
    await page.keyboard.press('Escape');
    await expect(next).toHaveText('查找岗位',{timeout:20_000});
    const goal = new URL(page.url()).searchParams.get('goal');
    assert.ok(goal);
    goalPath = goals+goal;
    await next.click();
    const jobs = () => api(goalPath+'/jobs');
    await expect.poll(async () => (await jobs()).runs[0]?.status,{timeout:100_000})
      .toMatch(/^(SUCCEEDED|PARTIAL|FAILED)$/);
    const {runs,items} = await jobs();
    assert.equal(runs.length,1);
    const [run] = runs;
    assert.equal(run.request.keyword,direction);
    assert.equal(run.result.origin,sourceLive?'source_live':'offline_fixture');
    evidence.research={id:run.id,status:run.status,result:run.result};
    assert.ok(run.status==='SUCCEEDED'||(sourceLive&&run.status==='PARTIAL'));
    let expectedSnapshot:string|undefined;
    if (sourceLive) {
      const eligible = items.filter((item:{run_id:string;included:boolean;snapshot_id:string})=>
        item.run_id===run.id && item.included && run.result.matches.some(
          (match:{snapshot_id:string;outcome:string})=>match.snapshot_id===item.snapshot_id&&match.outcome!=='excluded'));
      const candidate = eligible.find((item:{payload:{title:string}})=>/后台|后端/.test(item.payload.title))??eligible[0];
      assert.ok(candidate,'the actual source returned no selectable position');
      assert.ok(candidate.payload.responsibilities && candidate.payload.requirements);
      assert.ok(candidate.source_url && candidate.content_sha256);
      expectedSnapshot=candidate.snapshot_id;
      positionTitle=candidate.payload.title;
      evidence.actualJob=candidate;
    }
    await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'工作台',exact:true}).click();
    await expect(next).toHaveText('查看岗位短名单');
    await next.click();
    const card = research.locator('.job-card').filter({has:page.getByRole('heading',{name:positionTitle,exact:true})}).first();
    await expect(card).toBeVisible();
    // The select button and the acknowledgement checkbox live in the card body, which is
    // only rendered when the card is expanded (JobResearchPanel isJobExpanded: the first
    // card is open by default, others are not). Expand the target card if needed.
    const choose = card.getByRole('button',{name:'选择该岗位'});
    if(!(await choose.count())) await card.locator('.d-job-card-head').click();
    const acknowledge = card.getByRole('checkbox',{name:/我知悉/});
    if(await acknowledge.count()) await acknowledge.check();
    await choose.click();
    await expect(page.getByTestId('selected-job-next')).toBeVisible();
    snapshotId = (await jobs()).selected.snapshot_id;
    assert.ok(snapshotId);
    if(expectedSnapshot) assert.equal(snapshotId,expectedSnapshot);
    evidence.snapshotId=snapshotId;
  });
  await step('import_resume_and_open_same_position', async () => {
    await page.getByTestId('selected-job-open-materials').click();
    await expect(page.getByTestId('materials-goal')).toHaveText(positionTitle);
    const sources = page.getByRole('region',{name:'材料来源'});
    await sources.getByRole('textbox',{name:'名称'}).fill('合成订单接口简历');
    await sources.getByRole('textbox',{name:'材料正文'}).fill('我用 Java 实现了订单查询接口，并验证了重复请求。');
    await sources.getByRole('button',{name:'保存这段材料'}).click();
    await expect(sources.getByText('合成订单接口简历',{exact:true})).toBeVisible();
    await page.getByTestId('resume-import').click();
    await expect(page.getByTestId('draft-version-1')).toBeAttached();
    draftId = (await api(goalPath+'/materials')).drafts[0].id;
    const preparationResponse = page.waitForResponse(response =>
      response.request().method()==='POST' && new URL(response.url()).pathname===goalPath+'/interview-preparations');
    await page.getByTestId('draft-next-interview').click();
    const firstPreparation = await preparationResponse;
    evidence.firstPreparation={status:firstPreparation.status()};
    assert.equal(firstPreparation.status(),202,await firstPreparation.text());
    await expect(page.getByTestId('pipeline-role-choice')).toHaveCount(0);
    // The confirm-stage CTA renders as 确认计划并开始这场 → when the next action is start.
    await expect(next).toHaveText(/开始这场/,{timeout:workTimeout});
    const prepared = await api(goalPath+'/interview-preparations/current');
    assert.equal(prepared.plan.selection.snapshot_id,snapshotId);
    assert.equal(prepared.plan.draft.id,draftId);
    const sections = prepared.plan.jd_coverage.map((row:{section:string})=>row.section);
    assert.ok(sections.includes('responsibility')&&sections.includes('required'));
    evidence.preparation={id:prepared.id,selection:prepared.plan.selection,draftId,sections};
    await next.click();
    await expect(question).toBeVisible({timeout:workTimeout});
    sessionId = (await api(goalPath+'/interview-preparations/current')).session_id;
    const opened = await api(goalPath+'/interviews/'+sessionId);
    assert.equal(opened.target.snapshot_id,snapshotId);
    assert.equal(opened.draft_id,draftId);
    assert.ok(opened.resume_evidence.length);
    evidence.session={id:sessionId,target:opened.target,draftId};
  });
  await step('reload_answer_and_review', async () => {
    const first = await question.innerText();
    await page.reload();
    await expect(question).toHaveText(first,{timeout:25_000});
    const interviewPath = goalPath+'/interviews/'+sessionId;
    let answeredTechnicalQuestion = false;
    for(let i=0; i<(modelLive?1:6); ++i) {
      const before = await api(interviewPath);
      const asked = before.events.findLast((event:{kind:string}) => event.kind==='question');
      const answer = asked.payload.topic_id === 'project'
        ? '我用 Java 实现了订单查询接口，并验证了重复请求。'
        : modelLive ? '我还没有系统掌握这块，只能先说明我的理解，具体做法暂时答不上来。' : answerText;
      await page.locator('#interview-answer').fill(answer);
      await page.getByTestId('answer-submit').click();
      await expect.poll(async () => {
        const updated = await api(interviewPath);
        return updated.version>before.version && updated.status==='WAITING_FOR_USER';
      },{timeout:workTimeout}).toBe(true);
      await expect(question).not.toHaveText(asked.payload.text);
      if(modelLive) break;
      if(answer===answerText) {
        answeredTechnicalQuestion = true;
        break;
      }
    }
    if(!modelLive) assert.ok(answeredTechnicalQuestion,'a technical question was reached');
    await page.getByTestId('interview-stop').click();
    await expect(review).toBeVisible();
    const completed = await api(interviewPath);
    assert.equal(completed.status,'COMPLETED');
    assert.equal(completed.report.stop_reason,'user_stop');
    evidence.review={id:sessionId,events:completed.events,report:completed.report,run:completed.run};
    if(modelLive) {
      assert.equal(completed.events.filter((event:{kind:string})=>event.kind==='question').length,2);
      assert.equal(completed.events.filter((event:{kind:string})=>event.kind==='answer').length,1);
      return;
    }
    const [retest] = completed.report.retest;
    assert.ok(retest);
    ({observation_id:observationId,answer_id:answerId,question:focusedQuestion}=retest);
    await expect(review.getByText(answerText,{exact:true}).first()).toBeVisible();
  });
  await step(modelLive?'create_application_and_open_source_review':'create_application_and_retest', async () => {
    await page.getByTestId('review-to-applications').click();
    const detail = page.getByRole('region',{name:'投递详情'});
    await expect(detail).toContainText(positionTitle);
    const {items} = await api(goalPath+'/applications');
    assert.equal(items.length,1);
    applicationId = items[0].id;
    const application = await api(goalPath+'/applications/'+applicationId);
    assert.equal(application.status,'DRAFT');
    assert.deepEqual(application.events,[]);
    assert.equal(application.package.target.snapshot_id,snapshotId);
    assert.equal(application.package.material.id,draftId);
    assert.equal(application.package.source_session_id,sessionId);
    if(!modelLive) assert.ok(application.training_observations.some((o:{answer_id:string})=>o.answer_id===answerId));
    evidence.application={id:applicationId,status:application.status,package:application.package};
    await page.getByTestId('application-source-review').click();
    if(modelLive) {
      await expect(review).toBeVisible();
      return;
    }
    await page.getByTestId('review-start-retest-'+observationId).click();
    await expect(question).toHaveText(focusedQuestion,{timeout:25_000});
    await page.waitForURL(url=>Boolean(url.searchParams.get('interview'))&&url.searchParams.get('interview')!==sessionId);
    const focused = await api(goalPath+'/interviews/'+new URL(page.url()).searchParams.get('interview'));
    assert.equal(focused.target.snapshot_id,snapshotId);
    assert.equal(focused.run.model_requests,0);
    assert.equal(focused.events.find((e:{kind:string})=>e.kind==='question').payload.focus.source_answer_id,answerId);
    await page.getByTestId('interview-stop').click();
    await expect(review).toBeVisible();
  });
  if(!modelLive) {
  await step('exclude_retracted_observation', async () => {
    await api(goalPath+'/interview-memory/'+observationId+'/retract',{reason:'合成验收撤回这条观察'});
    const refused = await request(goalPath+'/interviews',{expected_version:(await api(goalPath)).version,
      mode:'coaching',focus_session_id:sessionId,focus_observation_id:observationId});
    assert.equal(refused.status(),409);
    assert.equal((await refused.json()).code,'focus_observation_not_retestable');
    const application = await api(goalPath+'/applications/'+applicationId);
    assert.ok(!application.training_observations.some((o:{answer_id:string})=>o.answer_id===answerId));
    await page.goto(base+'/?shell=desktop&goal='+goalPath.split('/').at(-1)+'&interview='+sessionId);
    await expect(review.getByText('该观察已撤回：合成验收撤回这条观察')).toBeVisible();
    await expect(page.getByTestId('review-start-retest-'+observationId)).toHaveCount(0);
  });
  await step('practice_direct_jd_without_resume', async () => {
    const direct = await api(goals,{request:'save_jd',message:'准备已有 JD 的第二个目标',
      jd_text:'岗位职责\n开发 FastAPI 接口。\n维护 React 前端。\n任职要求\n熟悉计算机网络。\n熟悉 PostgreSQL 事务，有 Kubernetes 经验优先。',
      conditions:{direction:'AI 应用开发'}});
    const directPath = goals+direct.id;
    await expect.poll(async () => (await api(directPath)).status,{timeout:20_000}).toBe('WAITING_FOR_TOOL');
    await page.goto(base+'/?shell=desktop&goal='+direct.id);
    await page.getByText(/自选训练重点/).first().click();
    await page.getByRole('textbox',{name:'完整模拟优先练习'}).fill('FastAPI、React、Go');
    await page.getByTestId('pipeline-full-sim').click();
    await expect(next).toHaveText(/开始这场/,{timeout:25_000});
    await expect(page.getByTestId('pipeline-plan-focus')).toContainText('未匹配到 JD：Go');
    const preview = await api(directPath+'/interview-preparations/current');
    assert.deepEqual(preview.plan.preferred_topics,['FastAPI','React','Go']);
    assert.deepEqual(preview.plan.unmatched_preferences,['Go']);
    const clauses = preview.plan.jd_coverage as {quote:string;importance?:string;user_preferred?:boolean}[];
    assert.deepEqual(clauses.filter(row=>row.user_preferred).map(row=>row.quote),['开发 FastAPI 接口','维护 React 前端']);
    assert.ok(clauses.some(row=>row.quote.includes('PostgreSQL')&&!row.user_preferred));
    assert.equal(clauses.find(row=>row.quote.includes('PostgreSQL'))?.importance,'core');
    assert.equal(clauses.find(row=>row.quote.includes('Kubernetes'))?.importance,'optional');
    evidence.directFocus={preferred:preview.plan.preferred_topics,unmatched:preview.plan.unmatched_preferences,clauses};
    await next.click();
    await expect(question).toBeVisible({timeout:30_000});
    const prepared = await api(directPath+'/interview-preparations/current');
    const opened = await api(directPath+'/interviews/'+prepared.session_id);
    assert.equal(opened.target.kind,'user_jd');
    assert.equal(opened.draft_id,null);
    assert.equal(opened.resume_evidence?.length??0,0);
    assert.ok(opened.events.every((event:{kind:string;payload:{topic_id?:string}}) =>
      event.kind!=='question' || event.payload.topic_id!=='project'));
    await page.getByTestId('interview-stop').click();
    await expect(review).toBeVisible();
    const jdCoverage=page.getByTestId('review-jd-coverage');
    await jdCoverage.locator('summary').click();
    await expect(jdCoverage.locator('summary')).toContainText(/岗位考点 · 已问到 · 核心 \d\/4 项 · 全部 \d\/\d+ 项/);
    await expect(jdCoverage.getByText(/加分／可选 · 有 Kubernetes 经验优先/)).toBeVisible();
    await expect(page.getByTestId('review-to-applications')).toHaveText('选择岗位并记录投递');
  });
  }
  assert.deepEqual(errors,[]);
  status = 'passed';
} finally {
  await writeFile(join(out,'result.json'), JSON.stringify({status,steps,
    failedStep:status==='failed'?currentStep:null,
    failedStepElapsedMs:status==='failed'?Math.round(performance.now()-startedAt):null,
    goal:createdGoal,
    pageErrors:errors,sourceLive,modelLive,evidence},null,2));
  await browser.close();
}
