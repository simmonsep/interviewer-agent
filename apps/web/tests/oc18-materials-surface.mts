// OC-18 A acceptance: the rail's 题库 shortcut and the settings subpage are one surface.
// It runs without a job goal: banks are global, and only the written/interview actions need one.
//
//   OC18_BASE=http://127.0.0.1:5174 node apps/web/tests/oc18-materials-surface.mts
//   PLAYWRIGHT_EXECUTABLE_PATH=/usr/bin/chromium (optional browser override)
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {mkdirSync,writeFileSync} from 'node:fs';
import {join,resolve} from 'node:path';
import {chromium,expect,type Page} from '@playwright/test';
import {browserExecutable} from './browser.mts';

const root = resolve(import.meta.dirname, '../../..');
const base = process.env.OC18_BASE ?? 'http://127.0.0.1:5174';
const out = resolve(process.env.OC18_OUTPUT ?? join(root, 'docs/records/opencode-sandbox/oc-18-shots'));
mkdirSync(out, {recursive: true});

const browser = await chromium.launch({executablePath: browserExecutable(), headless: true});
const errors: string[] = [];
try {
  const page: Page = await browser.newPage({viewport: {width: 1280, height: 900}});
  page.on('pageerror', error => errors.push(error.message));
  const account = {name: '面试资料验收', email: `oc18-${randomUUID()}@example.com`,
    password: `Synthetic-${randomUUID()}-42!`};
  const signup = await page.request.post(`${base}/api/auth/sign-up/email`,
    {headers: {Origin: base}, data: account});
  assert.equal(signup.status(), 200, await signup.text());

  await page.goto(`${base}/?shell=desktop`, {waitUntil: 'domcontentloaded'});
  await page.getByLabel('求职意向或补充说明').waitFor({timeout: 30_000});

  // 1. The rail shortcut opens the same settings surface and focuses 题库, with no goal.
  await page.locator('.d-nav-item[title="题库"]').click();
  await expect(page.getByTestId('settings-pane')).toBeVisible();
  await expect(page.getByTestId('desktop-page')).toHaveText('面试资料');
  await expect(page.getByTestId('settings-tab-materials')).toHaveAttribute('aria-current', 'page');
  await expect(page.getByTestId('interview-materials')).toHaveCount(1);
  await expect(page.getByTestId('banks-pane')).toHaveCount(1);
  // The list arrives from GET /api/question-banks after mount, so wait for the built-in
  // cards instead of reading the first synchronous count (which is 0 on a cold load).
  const builtin = page.locator('[data-testid="banks-pane"] .d-bank');
  await expect.poll(() => builtin.count(), {timeout: 20_000}).toBeGreaterThanOrEqual(3);
  await expect(builtin.first()).toBeVisible();
  // Part 3 may leave the page at a scrolled section; the shortcut focuses 题库 again.
  await page.locator('.d-nav-item[title="题库"]').click();
  await expect(page.getByTestId('banks-pane')).toHaveCount(1);
  expect(await page.getByRole('button', {name: '选题'}).count()).toBe(0);
  await expect(page.getByTestId('banks-pane')).toContainText('管理和导入题库不需要求职目标');
  await page.screenshot({path: join(out, '01-rail-to-materials.png')});

  // 2. Leaving to 通用设置 and coming back reuses the same panel and the same bank versions.
  const versions = async () => page.locator('[data-testid="banks-pane"] .d-bank-meta .d-num')
    .allInnerTexts();
  const before = await versions();
  await page.getByTestId('settings-tab-general').click();
  await expect(page.getByTestId('interview-materials')).toHaveCount(0);
  await expect(page.getByTestId('connectors-section')).toBeVisible({timeout: 20_000});
  await page.getByTestId('settings-tab-materials').click();
  await expect(page.getByTestId('banks-pane')).toHaveCount(1);
  await expect.poll(versions, {timeout: 20_000,
    message: 'bank versions changed while switching settings tabs'}).toEqual(before);

  // 3. The in-page jump moves keyboard focus to the target section heading.
  await page.getByRole('button', {name: '面经与 Wiki'}).click();
  await expect(page.locator('#materials-experience-title')).toBeFocused();
  await expect(page.getByTestId('materials-experience')).toContainText('面经与 Wiki');
  await page.getByRole('button', {name: '题库', exact: true}).last().click();
  await expect(page.locator('#materials-banks-title')).toBeFocused();

  // 3b. The Agent artifacts 题库 row (记录与配置) uses the same route as the rail shortcut:
  // 面试资料 settings with the bank section focused — not 材料与简历.
  await page.getByTestId('nav-artifacts').click();
  const bankRow = page.locator('[data-testid="artifacts-pane"] .d-agent-artifact', {hasText: '题库'});
  await expect(bankRow).toHaveCount(1);
  await bankRow.click();
  await expect(page.getByTestId('settings-pane')).toBeVisible();
  await expect(page.getByTestId('materials-pane')).toBeHidden();
  await expect(page.getByTestId('desktop-page')).toHaveText('面试资料');
  await expect(page.getByTestId('settings-tab-materials')).toHaveAttribute('aria-current', 'page');
  await expect(page.locator('#materials-banks-title')).toBeFocused();
  await expect(builtin.first()).toBeVisible();

  // 4. Narrow window: the same page still fits, and focus stays on a visible control.
  await page.setViewportSize({width: 760, height: 600});
  await page.waitForTimeout(400);
  const narrow = await page.evaluate(() => ({
    overflowX: document.documentElement.scrollWidth > document.documentElement.clientWidth,
    railWidth: document.querySelector('.desktop-rail')?.getBoundingClientRect().width ?? 0,
  }));
  assert.equal(narrow.overflowX, false, `horizontal overflow at 760x600 (rail ${narrow.railWidth})`);
  await page.getByTestId('settings-tab-general').focus();
  await page.keyboard.press('Shift+Tab');
  const focused = await page.evaluate(() => document.activeElement?.textContent?.trim() ?? '');
  assert.ok(focused.length > 0, 'keyboard focus left the page');
  await page.getByTestId('nav-materials').focus();
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('settings-tab-materials')).toHaveAttribute('aria-current', 'page');
  await page.screenshot({path: join(out, '02-narrow-materials.png')});

  assert.deepEqual(errors, []);
  writeFileSync(join(out, 'result.json'), JSON.stringify({
    base, account: account.email, bank_versions: before, narrow, page_errors: errors,
    checks: ['rail_settings_same_surface', 'no_goal_banks', 'tab_switch_keeps_versions',
      'jump_focus', 'artifact_bank_route', 'narrow_no_overflow'],
  }, null, 2));
  console.log('PASS rail -> 面试资料 -> 通用设置 -> back; no goal; versions stable; 0 page errors');
} finally {
  await browser.close();
}