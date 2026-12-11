import assert from 'node:assert/strict';
import {writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {chromium, expect} from '@playwright/test';

const base='http://127.0.0.1:5174';
const {email,password,out}=JSON.parse(process.env.RESEARCH_HANDOFF_FIXTURE??'{}');
assert.ok(email&&password&&out);
const browser=await chromium.launch({headless:true,
  executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
try {
  const page=await browser.newPage({viewport:{width:1280,height:900}});
  const errors:string[]=[];
  page.on('pageerror',error=>errors.push(error.message));
  const login=await page.request.post(base+'/api/auth/sign-in/email',{
    headers:{Origin:base}, data:{email,password},
  });
  assert.equal(login.status(),200);
  await page.goto(base+'/?shell=desktop');
  const omni=page.getByRole('textbox',{name:'一句话交给 Agent'});
  const next=page.getByTestId('workbench-next-action');
  // The one-sentence input is now the clickable Agent chatbot (dialog), opened from the top bar.
  await page.getByTestId('agent-bot-trigger').click();
  await omni.fill('我想找开发实习，岗位方向还没确定。');
  await page.getByTestId('agent-omnibox-send').click();
  await page.keyboard.press('Escape');
  await expect(next).toHaveText('补充求职条件',{timeout:20_000});
  await expect(page.getByTestId('agent-pipeline')).toContainText('目标城市是硬要求还是偏好');
  await next.click();
  await expect(omni).toBeFocused();
  await page.getByRole('textbox',{name:'确认方向（可选）',exact:true}).fill('Java 后端');
  await omni.fill('方向确定为 Java 后端，先帮我看看公开岗位。');
  await page.getByTestId('agent-omnibox-send').click();
  await page.keyboard.press('Escape');
  await expect(next).toHaveText('查找岗位',{timeout:20_000});
  const goal=new URL(page.url()).searchParams.get('goal');
  assert.ok(goal);
  await next.click();
  const research=page.getByTestId('research-pane');
  await expect(research).toBeVisible();
  await expect(research.getByRole('textbox',{name:'查询关键词'})).toHaveValue('Java 后端');

  async function jobs(){
    const response=await page.request.get(base+`/api/career-goals/${goal}/jobs`);
    assert.ok(response.ok());
    return response.json();
  }
  await expect.poll(async ()=>(await jobs()).runs[0]?.status,{timeout:20_000}).toBe('SUCCEEDED');
  const searched=await jobs();
  assert.equal(searched.runs.length,1);
  assert.equal(searched.runs[0].request.keyword,'Java 后端');
  assert.equal(searched.runs[0].request.source_id,'tme-campus');
  assert.equal(searched.runs[0].result.origin,'offline_fixture');
  await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'工作台',exact:true}).click();
  await expect(next).toHaveText('查看岗位短名单');
  await next.click();
  const card=research.locator('.job-card').filter({has:page.getByRole('button',{name:'选择该岗位'})}).first();
  const accept=card.getByRole('checkbox',{name:/我知悉/});
  if(await accept.count()) await accept.check();
  await card.getByRole('button',{name:'选择该岗位'}).click();
  await expect(research.getByText('已选择岗位用于后续准备',{exact:false})).toBeVisible();
  const selected=await jobs();
  assert.equal(selected.runs.length,1);
  assert.ok(selected.selected?.snapshot_id);
  assert.deepEqual(errors,[]);
  await writeFile(join(out,'result.json'),JSON.stringify({
    clarificationFocused:true,keyword:searched.runs[0].request.keyword,
    researchRuns:1,source:searched.runs[0].result.origin,selected:true,pageErrors:errors,
  },null,2));
  console.log('PASS clarification, same-goal search, refreshed shortlist, and explicit selection');
} finally {
  await browser.close();
}
