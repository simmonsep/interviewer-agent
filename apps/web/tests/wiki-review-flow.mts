import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {chromium, expect} from '@playwright/test';

const fixture = JSON.parse(process.env.WIKI_FLOW_FIXTURE ?? '{}') as {
  email: string; password: string; goalId: string; sessionId: string;
  nextGoalId: string; nextVersion: number; sourceUrl: string; title: string; out: string;
  cdpUrl?: string;
};
assert.ok(fixture.sessionId && fixture.nextGoalId && fixture.email);
const base = fixture.cdpUrl ? 'http://127.0.0.1:3100' : 'http://127.0.0.1:5174';
const browser = fixture.cdpUrl ? await chromium.connectOverCDP(fixture.cdpUrl) : await chromium.launch({headless: true,
  executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
const nativePage = fixture.cdpUrl ? browser.contexts()[0]?.pages()[0] : undefined;
try {
  const page = fixture.cdpUrl ? nativePage : await browser.newPage({viewport: {width: 1280, height: 900}});
  assert.ok(page, 'workbench_window_missing');
  if (fixture.cdpUrl) await page.waitForURL(`${base}/**`, {timeout: 30_000});
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('dialog', dialog => void dialog.accept());
  const login = await page.request.post(base + '/api/auth/sign-in/email', {
    headers: {Origin: base}, data: {email: fixture.email, password: fixture.password},
  });
  assert.equal(login.status(), 200);
  async function request(path: string, body?: unknown) {
    const result = body ? await page.request.post(base + path, {
      data: body, headers: {Origin: base, 'Idempotency-Key': randomUUID()},
    }) : await page.request.get(base + path);
    assert.ok(result.ok(), `${result.status()} ${path}`);
    return result.json();
  }
  const wikiPath = '/api/runtime/interview-wiki';
  const sessionPath = `/api/career-goals/${fixture.goalId}/interviews/${fixture.sessionId}`;
  const sessionUrl = (goal: string, session: string) => `${base}/?shell=desktop&goal=${goal}&interview=${session}`;

  await page.goto(sessionUrl(fixture.goalId, fixture.sessionId));
  await expect(page.getByTestId('interview-stop')).toBeVisible({timeout: 20_000});
  assert.deepEqual((await request(wikiPath)).items, []);
  await page.getByTestId('interview-stop').click();
  await expect(page.getByTestId('interview-review')).toBeVisible();
  await expect(page.getByTestId('review-experience-references')).toHaveCount(0);
  const original = await request(sessionPath);
  assert.equal(original.report.questions, 1);
  assert.equal(original.report.experience_references, undefined);

  await page.getByRole('button', {name: '查看面试 Wiki'}).click();
  const wiki = page.getByTestId('interview-wiki');
  await expect(wiki.locator('summary')).toBeFocused();
  const draft = wiki.getByTestId('wiki-entry-pending');
  await expect(draft.getByRole('heading', {name: fixture.title})).toBeVisible();
  await expect(draft.getByRole('link')).toHaveAttribute('href', fixture.sourceUrl);
  await page.screenshot({path: join(fixture.out, 'wiki-pending.png')});
  await draft.getByRole('button', {name: '发布供下次练习'}).click();
  await expect(wiki.getByTestId('wiki-entry-active')).toContainText(fixture.title);
  const [published] = (await request(wikiPath)).items;
  assert.equal(published.status, 'active');
  assert.equal(published.source_event_id, undefined);

  const apply = `/api/career-goals/${fixture.nextGoalId}/interview-preparations`;
  const started = await request(apply, {expected_version: fixture.nextVersion, role:'ai-application',
    profile: 'full', use_resume: false});
  const prepPath = apply + '/' + started.id;
  await expect.poll(async () => (await request(prepPath)).status, {timeout: 20_000}).toBe('WAITING_FOR_USER');
  const ready = await request(prepPath);
  assert.equal(ready.plan.wiki_question_count, 1);
  await request(prepPath + '/confirm', {expected_version: ready.version,
    plan_sha256: ready.plan_sha256, decision: 'approve'});
  await expect.poll(async () => (await request(prepPath)).status, {timeout: 20_000}).toBe('SUCCEEDED');
  const next = await request(prepPath);
  await page.goto(sessionUrl(fixture.nextGoalId, next.session_id));
  await expect(page.getByTestId('interview-wiki-source')).toBeVisible({timeout: 20_000});
  const nextSession = await request(`/api/career-goals/${fixture.nextGoalId}/interviews/${next.session_id}`);
  const [question] = nextSession.events.filter((event: {kind: string}) => event.kind === 'question');
  assert.equal(question.payload.source, 'wiki_reused');
  assert.equal(question.payload.wiki.id, published.id);
  await page.screenshot({path: join(fixture.out, 'wiki-next-session.png')});
  assert.deepEqual(errors, []);
  await writeFile(join(fixture.out, 'result.json'), JSON.stringify({
    surface: fixture.cdpUrl ? 'tauri-webview2' : 'edge',
    completed: true, previous_question_count: original.report.questions, previous_source_used: false,
    wiki_id: published.id, next_session: next.session_id, actual_source: question.payload.source, page_errors: errors,
  }, null, 2));
  console.log('PASS finish -> review Wiki draft -> publish -> reuse in new interview; 0 page errors');
} finally {
  try {
    if (nativePage?.url().startsWith(base + '/')) await nativePage.evaluate(async () => {
      const key = 'py-local-identity';
      const identity = JSON.parse(localStorage.getItem(key) ?? '{}') as {email?: string};
      const id = /^local-([0-9a-f-]{36})@desktop\.example\.com$/i.exec(identity.email ?? '')?.[1];
      const core = (window as Window & {__TAURI__?: {core?: {invoke: (command: string, args: object) => Promise<void>}}})
        .__TAURI__?.core;
      // The desktop runner uses a fresh profile. Clear only its first-run test identity.
      if (id && core) await core.invoke('local_identity_secret_clear', {id});
      localStorage.removeItem(key);
    });
  } finally {
    await browser.close();
  }
}
