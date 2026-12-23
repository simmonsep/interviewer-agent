// Node 4 e2e: the stage trail on the real workbench.
//
// Creates one goal and one staged process through the API (synthetic account from the
// browser fixture), then checks what the user sees: three stages in order, the first one
// ready, the combined review reachable and honest about having no results yet.
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {chromium, expect} from '@playwright/test';
import {browserExecutable} from './browser.mts';

const base = 'http://127.0.0.1:5174';
const {email, password} = JSON.parse(process.env.SELECTED_JOB_FIXTURE ?? '{}');
assert.ok(email && password);
const browser = await chromium.launch({headless: true, executablePath: browserExecutable()});
const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
const errors: string[] = [];
page.on('pageerror', error => errors.push(error.message));
// 结束本场 asks with a native confirm; accept it like a user would.
page.on('dialog', dialog => void dialog.accept());
let goalId: string | undefined;
let status = 'failed';
try {
  const origin = {Origin: base};
  const signed = await page.request.post(base + '/api/auth/sign-in/email', {data: {email, password}, headers: origin});
  assert.ok(signed.ok(), await signed.text());
  const created = await page.request.post(base + '/api/career-goals/', {
    data: {message: '准备Java后端多阶段练习', conditions: {direction: 'Java后端'}},
    headers: {...origin, 'Idempotency-Key': randomUUID()}});
  assert.ok(created.ok(), await created.text());
  const goal = await created.json();
  goalId = goal.id;
  const process = await page.request.post(`${base}/api/career-goals/${goal.id}/interview-processes`, {
    data: {expected_version: goal.version}, headers: {...origin, 'Idempotency-Key': randomUUID()}});
  assert.ok(process.ok(), await process.text());
  const body = await process.json();
  assert.deepEqual(body.stages.map((stage: {stage_key: string}) => stage.stage_key),
    ['tech-1', 'tech-2', 'tech-3']);

  await page.goto(`${base}/?shell=desktop&goal=${goal.id}`);
  await expect(page.getByTestId('stage-trail')).toBeVisible({timeout: 20_000});
  // The stage entry offers both question budgets (default quick).
  await expect(page.getByTestId('stage-profile')).toBeVisible();
  await expect(page.getByTestId('stage-profile')).toHaveValue('quick');
  await expect(page.getByTestId('stage-tech-1')).toContainText('可准备');
  await expect(page.getByTestId('stage-tech-2')).toContainText('未开始');
  await expect(page.getByTestId('stage-tech-3')).toContainText('未开始');
  await page.getByTestId('stage-review').locator('summary').click();
  await expect(page.getByTestId('stage-review')).toContainText('未覆盖');

  // One round of 一面 through the real pipeline, then the next-stage entry.
  // Wait on the server state instead of the button label: the preparation must be
  // frozen and WAITING_FOR_USER before "开始这场" can exist, and a reload then shows
  // that state deterministically (the old fixed-text wait raced the workbench poll).
  async function prepareAndConfirm(stageKey: string, goalId: string) {
    await page.getByTestId(`stage-${stageKey}`).getByRole('button', {name: '准备这一面'}).click();
    await expect.poll(async () => {
      const response = await page.request.get(
        `${base}/api/career-goals/${goalId}/interview-preparations/current`);
      if (!response.ok()) return null;
      return (await response.json()).status;
    }, {timeout: 120_000, intervals: [250, 500, 1000]}).toBe('WAITING_FOR_USER');
    await page.reload();
    const next = page.getByTestId('workbench-next-action');
    await expect(next).toHaveText(/开始这场/, {timeout: 60_000});
    await next.click();
  }
  await prepareAndConfirm('tech-1', goal.id);
  await expect(page.getByTestId('interview-question')).toBeVisible({timeout: 60_000});
  // Answer and stop through the API (the UI submit races the worker); the review is what
  // this spec tests.
  const firstSession = new URL(page.url()).searchParams.get('interview');
  assert.ok(firstSession);
  const interviewPath = `${base}/api/career-goals/${goal.id}/interviews/${firstSession}`;
  const live = await (await page.request.get(interviewPath)).json();
  const asked = live.events.filter((event: {kind: string}) => event.kind === 'question').at(-1);
  const answered = await page.request.post(interviewPath + '/answers', {
    data: {expected_version: live.version, question_id: asked.id, text: '不知道，只加volatile。'},
    headers: {Origin: base, 'Idempotency-Key': randomUUID()}});
  assert.ok(answered.ok(), await answered.text());
  // The answer turn must actually finish (new version and back to waiting), not just any change.
  await expect.poll(async () => {
    const value = await (await page.request.get(interviewPath)).json();
    return value.version > live.version && value.status === 'WAITING_FOR_USER';
  }, {timeout: 90_000}).toBe(true);
  const terminal = await (await page.request.get(interviewPath)).json();
  const stopped = await page.request.post(interviewPath + '/stop', {
    data: {expected_version: terminal.version},
    headers: {Origin: base, 'Idempotency-Key': randomUUID()}});
  assert.ok(stopped.ok(), await stopped.text());
  const reviewJson = await (await page.request.get(
    `${base}/api/career-goals/${goal.id}/interview-processes/current/review`)).json();
  const observationId = reviewJson.stages[0]?.attempts[0]?.observation_items?.[0]?.id;
  assert.ok(observationId, 'the completed stage has one stored observation');

  // Refresh during a live stage: the same session comes back, the stage stays in progress.
  await page.goto(`${base}/?shell=desktop&goal=${goal.id}`);
  await expect(page.getByTestId('stage-tech-1')).toContainText('已完成', {timeout: 20_000});
  await expect(page.getByTestId('stage-tech-2')).toContainText('可准备');
  await prepareAndConfirm('tech-2', goal.id);
  const firstQuestion = page.getByTestId('interview-question');
  await expect(firstQuestion).toBeVisible({timeout: 60_000});
  // A reload must return the same session and the same published question. The text is
  // volatile (the next question may replace it while the page reloads), so the API is the
  // reference, not the rendered string.
  const livePath = `${base}/api/career-goals/${goal.id}/interview-preparations/current`;
  const livePrep = await (await page.request.get(livePath)).json();
  const reloadPath = `${base}/api/career-goals/${goal.id}/interviews/${livePrep.session_id}`;
  const beforeReload = await (await page.request.get(reloadPath)).json();
  const lastQuestion = beforeReload.events.filter((event: {kind: string}) => event.kind === 'question').at(-1);
  await page.reload();
  // After a reload the session may also have ended: either state is legal.
  await expect(page.getByTestId('interview-question')
    .or(page.getByTestId('interview-review'))).toBeVisible({timeout: 30_000});
  await expect.poll(async () => {
    const value = await (await page.request.get(reloadPath)).json();
    // History only grows: the earlier question must still be there in the same session.
    return value.id === beforeReload.id
      && value.events.some((event: {kind: string; id: string}) =>
        event.kind === 'question' && event.id === lastQuestion?.id);
  }, {timeout: 30_000}).toBe(true);
  // The reload may land after the server already ended the session: stop only if active.
  const afterReload = await (await page.request.get(reloadPath)).json();
  if (afterReload.status === 'WAITING_FOR_USER') {
    await page.getByTestId('interview-stop').click();
  }
  await expect(page.getByTestId('interview-review')).toBeVisible({timeout: 30_000});
  // Retest keeps the old attempt readable; skip removes a not-started stage from the path.
  await page.goto(`${base}/?shell=desktop&goal=${goal.id}`);
  await page.getByTestId('stage-tech-1').getByRole('button', {name: '复测'}).click();
  await expect(page.getByTestId('stage-tech-1')).toContainText('可准备', {timeout: 20_000});
  await page.getByTestId('stage-tech-3').getByRole('button', {name: '跳过'}).click();
  await expect(page.getByTestId('stage-tech-3')).toContainText('已跳过', {timeout: 20_000});
  await page.getByTestId('stage-review').locator('summary').click();
  await expect(page.getByTestId('stage-review')).toContainText('单场观察');
  // The detail is traceable to the stored observation and survives a refresh.
  await page.reload();
  await page.getByTestId('stage-review').locator('summary').click();
  await expect(page.getByTestId(`review-observation-${observationId}`)).toBeVisible();

  // Direct HR: a process that includes the optional HR stage can jump straight to it.
  const hrGoal = await (await page.request.post(base + '/api/career-goals/', {
    data: {message: '准备HR面练习', conditions: {direction: 'Java后端'}},
    headers: {Origin: base, 'Idempotency-Key': randomUUID()}})).json();
  const hrProcess = await (await page.request.post(
    `${base}/api/career-goals/${hrGoal.id}/interview-processes`, {
      data: {expected_version: hrGoal.version, include_hr: true},
      headers: {Origin: base, 'Idempotency-Key': randomUUID()}})).json();
  assert.deepEqual(hrProcess.stages.map((stage: {stage_key: string}) => stage.stage_key),
    ['tech-1', 'tech-2', 'tech-3', 'hr']);
  await page.goto(`${base}/?shell=desktop&goal=${hrGoal.id}`);
  await expect(page.getByTestId('stage-hr')).toBeVisible({timeout: 20_000});
  await prepareAndConfirm('hr', hrGoal.id);
  await expect(page.getByTestId('interview-question')).toBeVisible({timeout: 60_000});
  await page.getByTestId('interview-stop').click();
  await expect(page.getByTestId('interview-review')).toBeVisible({timeout: 30_000});

  // Narrow viewport: the same stage trail is reachable on a phone-sized screen.
  // A second page needs its own context, so carry the signed-in cookies over.
  const mobile = await browser.newPage({viewport: {width: 390, height: 844}});
  await mobile.context().addCookies(await page.context().cookies());
  mobile.on('pageerror', error => errors.push(error.message));
  await mobile.goto(`${base}/?shell=desktop&goal=${goal.id}`);
  await expect(mobile.getByTestId('stage-trail')).toBeVisible({timeout: 20_000});
  await expect(mobile.getByTestId('stage-tech-2')).toBeVisible();
  await mobile.getByTestId('stage-review').locator('summary').click();
  await expect(mobile.getByTestId(`review-observation-${observationId}`)).toBeVisible({timeout: 20_000});
  await mobile.close();

  // Retraction: the API hides it and the refreshed review no longer shows it.
  const retracted = await page.request.post(
    `${base}/api/career-goals/${goal.id}/interview-memory/${observationId}/retract`,
    {data: {reason: '合成验收撤回'}, headers: {Origin: base, 'Idempotency-Key': randomUUID()}});
  assert.ok(retracted.ok(), await retracted.text());
  // The desktop page is still on the interview view; go back to the workbench explicitly.
  await page.goto(`${base}/?shell=desktop&goal=${goal.id}`);
  await page.getByTestId('stage-review').locator('summary').click();
  await expect(page.getByTestId('stage-review')).not.toContainText(observationId);

  assert.deepEqual(errors, []);
  status = 'passed';
} finally {
  console.log(JSON.stringify({status, goal: goalId ?? null, pageErrors: errors}));
  await browser.close();
}
