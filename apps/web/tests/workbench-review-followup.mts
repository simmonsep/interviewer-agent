import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {chromium, expect} from '@playwright/test';

const base = 'http://127.0.0.1:5174';
const {email,password,out} = JSON.parse(process.env.SELECTED_JOB_FIXTURE ?? '{}');
assert.ok(email && password && out);
const browser = await chromium.launch({headless:true,
  executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
const page = await browser.newPage({viewport:{width:1280,height:900}});
const errors:string[] = [];
const checked:string[] = [];
page.on('pageerror',error=>errors.push(error.message));

async function api(path:string, body?:object) {
  const response = body ? await page.request.post(base+path,{data:body,
    headers:{Origin:base,'Idempotency-Key':randomUUID()}}) : await page.request.get(base+path);
  assert.ok(response.ok(),`${response.status()} ${path}: ${await response.text()}`);
  return response.json();
}

try {
  await api('/api/auth/sign-in/email',{email,password});
  const goal = await api('/api/career-goals/',{message:'准备 Java 面试',request:'save_jd',
    conditions:{direction:'Java 后端'}});
  const path = '/api/career-goals/'+goal.id;
  await expect.poll(async ()=>(await api(path)).status,{timeout:20_000}).toBe('WAITING_FOR_TOOL');
  const {id} = await api(path+'/interviews',{expected_version:1,role:'java-backend',max_questions:1,use_resume:false});
  const sessionPath = path+'/interviews/'+id;
  await expect.poll(async ()=>(await api(sessionPath)).status,{timeout:25_000}).toBe('WAITING_FOR_USER');
  const started = await api(sessionPath);
  await api(sessionPath+'/stop',{expected_version:started.version});
  const finished = await api(sessionPath);
  assert.equal(finished.status,'COMPLETED');

  const parent = finished.events.find((event:{kind:string})=>event.kind==='question');
  const cited = randomUUID();
  const quote = '用同步屏障控制写入时点';
  const answerText = ('先记录每个线程的读写顺序，再保存可重现的执行日志。\n'.repeat(20)) + quote+'。尾部原文。';
  const preparedQuestion = randomUUID();
  const wiki = {id:randomUUID(),version:3,topic_key:'wiki-test'};
  const followup = {parent_question_id:parent.id,source:'answer_followup',kind:'probe',
    question_id:'followup-test',text:`你提到「${quote}」。怎样验证两个线程是否同时到达屏障？`,
    adaptive_followup:{answer_id:cited,answer_quote:quote,question:'怎样验证两个线程是否同时到达屏障？'}};
  const fixture = {...finished, events:[
    {...parent,payload:{...parent.payload,source:'wiki_reused',wiki}},
    {id:cited,seq:parent.seq+1,kind:'answer',payload:{question_id:parent.id,text:answerText,assisted:false}},
    {id:randomUUID(),seq:parent.seq+2,kind:'question',payload:{...parent.payload,...followup}},
    {id:randomUUID(),seq:parent.seq+3,kind:'question',payload:{...parent.payload,...followup,
      question_id:'incomplete-origin',adaptive_followup:{...followup.adaptive_followup,answer_id:randomUUID()}}},
    {id:preparedQuestion,seq:parent.seq+4,kind:'question',
      payload:{...parent.payload,question_id:'prepared',source:'jd_generated',text:'怎样验证中间件调用顺序？'}},
  ], report:{...finished.report,questions:4,answers:1,public_references:[
    {id:'doc',title:'文档',question_title:'同名考点',url:'https://example.com/docs',
     quote:'来自此前发布的原文。',origin:'wiki_reused',wiki,question_event_ids:[parent.id]},
    {id:'doc',title:'文档',question_title:'同名考点',url:'https://example.com/docs',
     quote:'本场准备采用的原文。',origin:'current_preparation',question_event_ids:[preparedQuestion]},
    {id:'legacy',title:'旧文档',question_title:'历史记录',url:'https://example.com/docs/legacy',
     quote:'历史原文仍可查看。'},
  ]}};
  await page.route(base+sessionPath,route=>route.fulfill({json:fixture}));

  for (const shell of ['desktop','web']) {
    await page.setViewportSize(shell==='desktop'?{width:1280,height:900}:{width:390,height:844});
    await page.goto(base+`/?shell=${shell}&goal=${goal.id}&view=interview&interview=${id}`);
    const review = page.getByTestId('interview-review');
    const original = review.getByRole('article',{name:'第 1 题及作答'});
    const link = review.getByRole('button',{name:'回看第 1 题的原答'});
    const toggle = original.getByRole('button',{name:'展开完整回答'});
    await expect(review.getByTestId('review-origin-2')).toContainText('临场追问');
    await expect(review.getByTestId('review-origin-3')).toContainText('临场追问');
    await expect(link).toHaveCount(1);
    await expect(toggle).toHaveAttribute('aria-expanded','false');
    await link.focus();
    await page.keyboard.press('Enter');
    await expect(original).toBeFocused();
    await expect(original).toBeInViewport();
    await expect(original.getByRole('button',{name:'收起回答'})).toHaveAttribute('aria-expanded','true');
    await expect(original.locator('.d-review-answer-text')).toHaveText(answerText.replace(/\s+/g,' ').trim());
    const references = review.getByTestId('review-public-references');
    await references.locator('summary').click();
    await expect(references.getByText('复用 Wiki v3',{exact:false})).toBeVisible();
    await expect(references.getByText('本场查证',{exact:false})).toBeVisible();
    await expect(references.getByText('历史原文仍可查看。')).toBeVisible();
    await expect(references.getByRole('button')).toHaveCount(2);
    await references.getByRole('button',{name:'查看第 4 题'}).click();
    const prepared = review.getByRole('article',{name:'第 4 题及作答'});
    await expect(prepared).toBeFocused();
    await expect(prepared).toBeInViewport();
    await expect(prepared).toContainText('怎样验证中间件调用顺序？');
    checked.push(shell);
  }
  assert.deepEqual(errors,[]);
  await writeFile(join(out,'result.json'),JSON.stringify({checked,originalExpanded:true,unresolvedLinkHidden:true,
    wikiAndPreparationDistinguished:true,referenceJumpCorrect:true,pageErrors:errors},null,2));
  console.log('PASS follow-up original answer and sourced review navigation');
} finally {
  await browser.close();
}
