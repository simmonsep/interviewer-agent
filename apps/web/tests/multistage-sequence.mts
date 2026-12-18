// Node 4 e2e: walk 一面 -> 二面 -> 三面 in order without skipping, then read the combined review.
//
// Each round goes through the real workbench: 准备这一面 -> plan -> 确认 -> 出题 -> 结束本场.
// The assertions are about the process state the user sees, never about scores.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {randomUUID} from 'node:crypto';
import {chromium, expect} from '@playwright/test';
import {browserExecutable} from './browser.mts';

const base = 'http://127.0.0.1:5174';
// Default: job A, four stages. The holdout run passes its own JD and three stages.
const STAGES = (process.env.MS_STAGES ?? 'tech-1,tech-2,tech-3,hr').split(',');
const JD_FILE = process.env.MS_JD_FILE ?? 'fixtures/evaluation/real-jobs/real-a-agent-dev.txt';
const DIRECTION = process.env.MS_DIRECTION ?? 'AI应用开发';
// Arm configuration: A/B run isolated history, D runs the continuous handoff.
const HISTORY = process.env.MS_HISTORY ?? 'continuous';
const {email, password} = JSON.parse(process.env.SELECTED_JOB_FIXTURE ?? '{}');
assert.ok(email && password);
const browser = await chromium.launch({headless: true, executablePath: browserExecutable()});
const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
const errors: string[] = [];
page.on('pageerror', error => errors.push(error.message));
page.on('dialog', dialog => void dialog.accept());
let goalId: string | undefined;
let status = 'failed';
// One matching synthetic answer per QUESTION topic; an unknown topic is a recorded
// mismatch and stops the quality sample instead of reusing another stage's text.
// One controlled answer set shared with the Python export; keyed by topic and variant.
// No catch-all: an unknown topic or variant is a missing sample, not another stage text.
const CONTROLLED: Record<string, Record<string, string>> = JSON.parse(
  readFileSync('fixtures/evaluation/controlled-answers.json', 'utf8')).topics;
function controlledAnswer(topic: string, kind: string | undefined): string | undefined {
  const variant = kind === 'probe' || kind === 'adaptive' ? 'followup' : kind === 'retest' ? 'retest' : 'main';
  return CONTROLLED[topic]?.[variant];
}
const answered: {stage: string; questions: number; answers: number}[] = [];
// A question with no matching synthetic answer stops the quality sample.
const mismatches: {topic: string; question_id?: string}[] = [];
try {
  const origin = {Origin: base};
  assert.ok((await page.request.post(base + '/api/auth/sign-in/email',
    {data: {email, password}, headers: origin})).ok());
  const goal = await (await page.request.post(base + '/api/career-goals/', {
    data: {request: 'save_jd', message: '准备开发岗',
           jd_text: readFileSync(JD_FILE, 'utf8'),
           conditions: {direction: DIRECTION}},
    headers: {...origin, 'Idempotency-Key': randomUUID()}})).json();
  goalId = goal.id;
  // The coordinator turns the saved JD into a waiting tool request; then the goal is usable.
  await expect.poll(async () => (await (await page.request.get(
    `${base}/api/career-goals/${goal.id}`)).json()).status, {timeout: 30_000}).toBe('WAITING_FOR_TOOL');
  const fresh = await (await page.request.get(`${base}/api/career-goals/${goal.id}`)).json();
  assert.ok((await page.request.post(`${base}/api/career-goals/${goal.id}/interview-processes`, {
    data: {expected_version: fresh.version, include_hr: STAGES.includes('hr'), history_policy: HISTORY}, headers: {...origin, 'Idempotency-Key': randomUUID()}})).ok());

  const next = page.getByTestId('workbench-next-action');
  for (const [index, key] of STAGES.entries()) {
    await page.goto(`${base}/?shell=desktop&goal=${goal.id}`);
    const stage = page.getByTestId(`stage-${key}`);
    await expect(stage).toContainText(/可准备|已中止/, {timeout: 60_000});
    if (!(await stage.innerText()).includes('可准备')) {
      // A failed previous run leaves the stage stopped; retest it and continue.
      await stage.getByRole('button', {name: '复测'}).click();
      await expect(stage).toContainText('可准备', {timeout: 30_000});
    }
    if (index > 0) {
      // The previous stage is finished and the next entry was offered by the server.
      const previous = page.getByTestId(`stage-${STAGES[index - 1]}`);
      await expect(previous).toContainText(/已完成|已中止/);
    }
    await stage.getByRole('button', {name: '准备这一面'}).click();
    await expect(next).toHaveText(/开始这场/, {timeout: 120_000});
    await next.click();
    await expect(page.getByTestId('interview-question')).toBeVisible({timeout: 60_000});
    // Answer through the interface. The short sample is 1/2/1/1: 二面 answers twice.
    const preparation = await (await page.request.get(
      `${base}/api/career-goals/${goal.id}/interview-preparations/current`)).json();
    const sessionId = preparation.session_id;
    assert.ok(sessionId, 'the stage preparation opened a session');
    const interviewPath = `${base}/api/career-goals/${goal.id}/interviews/${sessionId}`;
    // Answer until the stage ends on the server's terms (bounded by the full question count).
    for (let round = 0; round < 14; round += 1) {
      const before = await (await page.request.get(interviewPath)).json();
      if (before.status !== 'WAITING_FOR_USER') break;
      const asked = before.events.filter((event: {kind: string}) => event.kind === 'question').at(-1);
      const topic = String(asked?.payload?.topic_id ?? '');
      const answer = controlledAnswer(topic, asked?.payload?.kind);
      if (!answer) {
        // No matching synthetic answer for this question: record it and stop the sample.
        mismatches.push({topic, question_id: asked?.payload?.question_id});
        break;
      }
      const answersBefore = before.events.filter((event: {kind: string}) => event.kind === 'answer').length;
      await page.locator('#interview-answer').fill(answer);
      await expect(page.locator('#interview-answer')).toHaveValue(answer);
      // Normal user path: after typing, wait until the button is enabled - no manual refresh.
      await expect(page.getByTestId('answer-submit')).toBeEnabled({timeout: 60_000});
      const [submitted] = await Promise.all([
        page.waitForResponse((response: {url: () => string}) =>
          response.url().includes(`/interviews/${sessionId}/answers`)),
        page.getByTestId('answer-submit').click(),
      ]);
      assert.ok(submitted.ok(), `${submitted.status()} ${await submitted.text()}`);
      await expect.poll(async () => {
        const value = await (await page.request.get(interviewPath)).json();
        // A legal end is fine too: the round then stops instead of waiting forever.
        return value.version > before.version
          && (value.status === 'WAITING_FOR_USER' || ['COMPLETED', 'FAILED', 'STALE'].includes(value.status));
      }, {timeout: 120_000}).toBe(true);
      const settled = await (await page.request.get(interviewPath)).json();
      if (settled.status !== 'WAITING_FOR_USER') break;
      const after = await (await page.request.get(interviewPath)).json();
      const answersAfter = after.events.filter((event: {kind: string}) => event.kind === 'answer');
      // Exactly one new answer, bound to the question that was on screen.
      assert.equal(answersAfter.length, answersBefore + 1);
      assert.equal(answersAfter.at(-1)?.payload?.question_id, asked.id);
      answered.push({stage: key, round, topic,
                     questions: after.events.filter((event: {kind: string}) => event.kind === 'question').length,
                     answers: answersAfter.length});
    }
    const settledState = await (await page.request.get(interviewPath)).json();
    if (settledState.status === 'WAITING_FOR_USER') {
      await page.getByTestId('interview-stop').click();
    }
    await expect(page.getByTestId('interview-review')).toBeVisible({timeout: 30_000});
  }
  // A stage may legally end early; every stage still has at least one answer.
  assert.ok(answered.length >= STAGES.length, JSON.stringify(answered));
  assert.ok(answered.some((round: {stage: string}) => round.stage === 'tech-2'),
    '二面 answers at least once');
  assert.ok(answered.every((round: {answers: number}) => round.answers >= 1), JSON.stringify(answered));

  await page.goto(`${base}/?shell=desktop&goal=${goal.id}`);
  for (const key of STAGES) {
    await expect(page.getByTestId(`stage-${key}`)).toContainText(/已完成|已中止/, {timeout: 60_000});
  }
  await page.getByTestId('stage-review').locator('summary').click();
  const review = page.getByTestId('stage-review');
  await expect(review).toContainText('单场观察');
  // The group heading is not asserted by free text (an observation summary may contain the
  // same words); the server-side review is checked directly instead.
  const reviewJson = await (await page.request.get(
    `${base}/api/career-goals/${goal.id}/interview-processes/current/review`)).json();
  assert.ok(reviewJson.stages.every((stage: {attempts: unknown[]}) => stage.attempts.length >= 1),
    JSON.stringify(reviewJson.stages.map((stage: {stage_key: string; attempts: unknown[]}) =>
      [stage.stage_key, stage.attempts.length])));
  assert.deepEqual(mismatches, [], JSON.stringify(mismatches));
  assert.deepEqual(errors, []);
  status = 'passed';
} finally {
  console.log(JSON.stringify({status, goal: goalId ?? null, pageErrors: errors}));
  await browser.close();
}
