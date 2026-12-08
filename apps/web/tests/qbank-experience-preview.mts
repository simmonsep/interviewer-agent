import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {chromium, expect} from '@playwright/test';

const base = process.env.QBT_BASE ?? 'http://127.0.0.1:5174';
const trainingEmail = process.env.EXPERIENCE_TRAINING_EMAIL;
const automatic = process.env.EXPERIENCE_AUTO_TRAINING === '1';
const browser = await chromium.launch({
  executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', headless: true,
});
try {
  const page = await browser.newPage();
  const pageErrors: string[] = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  const registration = await page.request.post(`${base}/api/auth/sign-up/email`, {
    headers: {Origin: base},
    data: {name: '面经预览验收', email: trainingEmail ?? `experience-${randomUUID()}@example.com`,
      password: 'Synthetic-preview-check-42!'},
  });
  assert.equal(registration.status(), 200);

  async function openImport() {
    await page.getByRole('navigation', {name: '主导航'}).first().waitFor();
    await page.locator('.d-nav-item').filter({hasText: '题库'}).first().click();
    await page.getByRole('region', {name: '导入题库'}).getByRole('button', {name: '展开'}).click();
  }

  let goal: {id:string}|null = null;
  if (trainingEmail) {
    const response = await page.request.post(`${base}/api/career-goals/`, {
      headers: {Origin: base, 'Idempotency-Key': randomUUID()},
      data: {message: '按岗位练习', request: 'save_jd', jd_text: '搭建 Python Agent 的工具回退与重试。',
        conditions: {direction: 'AI 应用开发'}},
    });
    assert.equal(response.status(), 202);
    goal = await response.json();
  }
  await page.goto(`${base}/?shell=desktop${goal ? '&goal=' + goal.id : ''}`);
  if (!goal) {
    await page.getByLabel('求职意向或补充说明').fill('想找 AI 应用开发实习。');
    await page.getByTestId('workbench-primary').click();
  }
  await page.getByTestId('career-progress').waitFor();
  await openImport();
  const source = ['一面约四十分钟。', ...Array.from({length: 32}, (_, index) =>
    `如何验证场景 ${index + 1} 的工具回退？`)].join('\n');
  await page.getByLabel('粘贴面经').fill(source);
  await page.getByRole('button', {name: '保存并整理面经'}).click();
  const panel = page.getByLabel('面经整理预览');
  await expect(panel).toContainText('识别到 32 道候选题');
  await expect(panel.getByLabel('用于普通训练匹配')).toBeChecked();
  await page.reload();
  await openImport();
  await expect(panel).toContainText('识别到 32 道候选题');
  await panel.getByText('粘贴的原文').click();
  await expect(panel.getByText(/一面约四十分钟/)).toBeVisible();
  if (!automatic) {
    await panel.getByText('出处与修改').nth(0).click();
    await panel.getByLabel('修改第 1 题').fill('工具已执行但响应丢失时，怎样安全恢复？');
    await panel.getByText('出处与修改').nth(1).click();
    await panel.getByLabel('保留第 2 题').uncheck();
    await panel.getByRole('button', {name: '整理为独立题库'}).click();
    await expect(panel).toContainText('已导入 31 道题，共 2 个题库。');
    await page.reload();
    await openImport();
    await expect(panel).toContainText('已导入 31 道题，共 2 个题库。');
    await panel.getByText('查看已入库题目与出处').click();
    await expect(panel.getByText('工具已执行但响应丢失时，怎样安全恢复？')).toBeVisible();
    await panel.getByText('出处', {exact: true}).first().click();
    await expect(panel.getByText('如何验证场景 1 的工具回退？', {exact: true})).toBeVisible();
    assert.deepEqual(pageErrors, []);
    console.log('PASS pasted experience -> preview -> edit and exclude -> 20+11 imported -> reload -> original source; 0 page errors');
  }
  if (goal) {
    const goalId = goal.id;
    await expect.poll(async () => {
      const response = await page.request.get(`${base}/api/career-goals/${goalId}`);
      return (await response.json()).status;
    }, {timeout: 20_000}).not.toMatch(/^(PENDING|RUNNING)$/);
    if (automatic) {
      const banks = await (await page.request.get(`${base}/api/question-banks`)).json();
      assert.equal(banks.banks.filter((item: {origin:string}) => item.origin === 'private').length, 0);
      await page.locator('.d-nav-item').filter({hasText: '工作台'}).first().click();
      await page.getByTestId('pipeline-full-sim').click();
    } else await panel.getByTestId('experience-practice').click();
    const primary = page.getByTestId('workbench-next-action');
    await expect(primary).toHaveText('开始这场', {timeout: 40_000});
    await expect(page.getByTestId('pipeline-plan-text')).toContainText(automatic
      ? '匹配到 6 道已保存的面经候选' : '31/31 道候选');
    const before = await page.request.get(`${base}/api/career-goals/${goal.id}/interviews`);
    assert.deepEqual((await before.json()).items, []);
    await primary.click();
    const question = page.getByTestId('interview-question');
    await expect(question).toBeVisible({timeout: 40_000});
    const openingQuestion = await question.innerText();
    await page.getByLabel('你的整场面试回答').fill('我会先确认工具结果和副作用，再决定是否重试。');
    await page.getByTestId('answer-submit').click();
    await expect(question).not.toHaveText(openingQuestion, {timeout: 40_000});
    await expect(page.getByTestId('answer-submit')).toBeVisible({timeout: 40_000});
    page.once('dialog', dialog => void dialog.accept());
    await page.getByRole('button', {name: '结束本场', exact: true}).first().click();
    const review = page.getByTestId(automatic ? 'review-saved-experience' : 'review-imported-experience');
    await expect(review).toContainText(/实际问到 [1-9]\d* 道/, {timeout: 40_000});
    await review.locator('summary').click();
    await expect(review.locator('blockquote').first()).toBeVisible();
    assert.deepEqual(pageErrors, []);
    console.log(automatic
      ? 'PASS saved source -> ordinary full simulation -> ask and answer -> original excerpt; no private bank; 0 page errors'
      : 'PASS confirmed source -> wait for approval -> ask and answer -> reported original excerpt; 0 page errors');
  }
} finally {
  await browser.close();
}
