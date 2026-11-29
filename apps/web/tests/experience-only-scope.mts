import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {chromium, expect} from '@playwright/test';

const base = process.env.EXPERIENCE_TRAINING_EMAIL ? 'http://127.0.0.1:5174' : undefined;
const email = process.env.EXPERIENCE_TRAINING_EMAIL;
assert.ok(base && email, 'base/email env required');
const browser = await chromium.launch({
  executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', headless: true,
});
try {
  const page = await browser.newPage();
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  const signup = await page.request.post(`${base}/api/auth/sign-up/email`, {
    headers: {Origin: 'http://127.0.0.1:3100'},
    data: {name: '只考这份验收', email, password: 'Synthetic-only-scope-42!'},
  });
  assert.equal(signup.status(), 200);
  const goal = await page.request.post(`${base}/api/career-goals/`, {
    headers: {Origin: 'http://127.0.0.1:3100', 'Idempotency-Key': randomUUID()},
    data: {message: '只考这份验收', request: 'save_jd', jd_text: '负责 Agent 评测并定位故障阶段。',
      conditions: {direction: 'AI 应用开发'}},
  });
  assert.equal(goal.status(), 202);
  const goalId = (await goal.json()).id;
  const source = ['一面约二十分钟。', '如何结合日志定位评测失败发生在工具选择还是执行阶段？'].join('\n');
  const preview = await page.request.post(`${base}/api/question-banks/experience-previews`, {
    headers: {Origin: 'http://127.0.0.1:3100', 'Idempotency-Key': randomUUID()},
    data: {source_text: source},
  });
  assert.equal(preview.status(), 201);
  const saved = await preview.json();
  const commit = await page.request.post(
    `${base}/api/question-banks/experience-previews/${saved.preview_id}/commit`, {
      headers: {Origin: 'http://127.0.0.1:3100', 'Idempotency-Key': randomUUID()},
      data: {source_sha256: saved.source_sha256, role: 'ai-application',
        questions: saved.questions.map((item: {start: number}) => ({start: item.start}))},
    });
  assert.equal(commit.status(), 201);

  await page.goto(`${base}/?shell=desktop&goal=${goalId}`);
  await page.getByTestId('career-progress').waitFor();
  await page.getByRole('navigation', {name: '主导航'}).first().waitFor();
  await page.locator('.d-nav-item').filter({hasText: '题库'}).first().click();
  await page.getByRole('region', {name: '导入题库'}).getByRole('button', {name: '展开'}).click();
  const only = page.getByTestId('experience-practice-only');
  await expect(only).toBeVisible();
  await only.click();
  await expect(page.locator('body')).toContainText('只考这份；材料问完即结束', {timeout: 30_000});
  assert.deepEqual(errors, []);
  console.log('PASS only-this-experience plan text; 0 page errors');
} finally {
  await browser.close();
}
