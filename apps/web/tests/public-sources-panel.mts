// Public source list -> Wiki draft -> withdraw. Browser override: PLAYWRIGHT_EXECUTABLE_PATH.
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {chromium, expect} from '@playwright/test';
import {browserExecutable} from './browser.mts';

const base = process.env.PUBLIC_SOURCES_BASE ?? 'http://127.0.0.1:5174';
const email = process.env.PUBLIC_SOURCES_EMAIL;
const password = process.env.PUBLIC_SOURCES_PASSWORD;
assert.ok(email && password, 'email/password env required');
const browser = await chromium.launch({
  executablePath: browserExecutable(), headless: true,
});
try {
  const page = await browser.newPage();
  const pageErrors: string[] = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  const login = await page.request.post(`${base}/api/auth/sign-in/email`, {
    headers: {Origin: base}, data: {email, password},
  });
  assert.equal(login.status(), 200);
  const goal = await page.request.post(`${base}/api/career-goals/`, {
    headers: {Origin: base, 'Idempotency-Key': randomUUID()},
    data: {message: '公开来源面板验收', request: 'save_jd',
      jd_text: '负责 Agent 评测并定位故障阶段。', conditions: {direction: 'AI 应用开发'}},
  });
  assert.equal(goal.status(), 202);
  const goalId = (await goal.json()).id;
  await page.goto(`${base}/?shell=desktop&goal=${goalId}`);
  await page.getByTestId('career-progress').waitFor();
  await page.getByRole('navigation', {name: '主导航'}).first().waitFor();
  await page.locator('.d-nav-item').filter({hasText: '题库'}).first().click();
  const panel = page.getByTestId('public-sources');
  await panel.waitFor();
  await panel.locator('summary').click();
  await expect(panel).toContainText('合成公开面经');
  await panel.getByRole('button', {name: '整理为 Wiki 草稿'}).click();
  await panel.getByLabel('标题').fill('评测失败的分阶段定位');
  await panel.getByLabel('主问题').fill('你会怎样结合日志区分工具选择、参数生成和外部执行三个阶段？');
  await panel.getByLabel('追问').fill('如果日志缺少工具入参，你先补哪一项？');
  await panel.getByLabel('逐字引文').fill('这一轮要求我结合日志分别定位工具选择、参数生成与外部执行三个阶段的问题。');
  await panel.getByRole('button', {name: '生成待审核草稿'}).click();
  await expect(panel).toContainText('已生成待审核 Wiki 草稿');
  await panel.getByRole('button', {name: '撤回'}).click();
  await expect(panel).not.toContainText('合成公开面经');
  assert.deepEqual(pageErrors, []);
  console.log('PASS public source list -> Wiki draft -> withdraw; 0 page errors');
} finally {
  await browser.close();
}
