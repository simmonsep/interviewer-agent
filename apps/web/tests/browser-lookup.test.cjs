/* Contract checks for browser.cjs with a temporary browsers root and a minimal fake for
 * the two @playwright/test members used (executablePath, _registry). No browser is launched.
 *
 *   node apps/web/tests/browser-lookup.test.cjs
 */
const assert = require('node:assert/strict');
const {mkdtempSync, mkdirSync, writeFileSync, rmSync} = require('node:fs');
const {tmpdir} = require('node:os');
const {join, resolve} = require('node:path');
const Module = require('node:module');

// Register only the fake module; real @playwright/test loads apply to every other request.
// Node 24 does not expand a bare name matched by _resolveFilename into <dir>/<name>.js, so
// the registry returns the file path (with its extension) of the fake module.
const fakeModule = join(__dirname, '__fake_playwright_module.cjs');
writeFileSync(fakeModule, 'module.exports = globalThis.__fakePlaywright;\n');
const fake = fakeModule;
const originalResolve = Module._resolveFilename;
Module._resolveFilename = function (request, ...rest) {
  if (request === '@playwright/test') return fake;
  return originalResolve.call(this, request, ...rest);
};

function load(chromiumFake) {
  globalThis.__fakePlaywright = {chromium: chromiumFake};
  delete require.cache[resolve(fakeModule)];
  delete require.cache[resolve('./browser.cjs', __dirname)];
  return require('./browser.cjs');
}

const root = mkdtempSync(join(tmpdir(), 'oc30r3-browsers-'));
const revision = 156;
const full = join(root, `chromium-${revision}`, 'chrome-linux64', 'chrome');
const shellPath = join(root, `chromium_headless_shell-${revision}`, 'chrome-linux64',
  'chrome-headless-shell');
const officialShell = join(root, `chromium_headless_shell-${revision}`,
  'chrome-headless-shell-linux64', 'chrome-headless-shell');
const olderShell = join(root, 'chromium_headless_shell-1000', 'chrome-headless-shell-linux64',
  'chrome-headless-shell');
const fakePath = join(root, 'custom-browser');

// 1.64.1 reports "<root>/chromium-156/chrome-linux64/chrome" and a registry that lists
// Chromium and Firefox together; the lookup must read neither the text nor Firefox.
const chromiumFake = {executablePath: () => full,
  get _registry() {
    return `chromium:${revision}\nfirefox:1497\nwindows chromium:1\n`;
  }};

function write(path) {
  mkdirSync(join(path, '..'), {recursive: true});
  writeFileSync(path, '');
}

try {
  process.env.PLAYWRIGHT_BROWSERS_PATH = root;

  // 1. Explicit path wins, and a missing one fails early.
  write(fakePath);
  process.env.PLAYWRIGHT_EXECUTABLE_PATH = fakePath;
  assert.equal(load(chromiumFake).browserExecutable(), fakePath);
  process.env.PLAYWRIGHT_EXECUTABLE_PATH = join(root, 'missing-browser');
  assert.throws(() => load(chromiumFake).browserExecutable(),
    /installed_browser_required: PLAYWRIGHT_EXECUTABLE_PATH=.* does not exist/);

  // 2. Only the shell is installed, at the revision the full registry points to.
  delete process.env.PLAYWRIGHT_EXECUTABLE_PATH;
  write(shellPath);
  assert.equal(load(chromiumFake).browserExecutable(), shellPath);

  // 3. The official Linux archive layout (chrome-headless-shell-linux64) is found too,
  //    and a pinned directory that is missing falls back to another installed revision.
  rmSync(join(root, `chromium_headless_shell-${revision}`), {recursive: true});
  write(officialShell);
  assert.equal(load(chromiumFake).browserExecutable(), officialShell);
  rmSync(join(root, `chromium_headless_shell-${revision}`), {recursive: true});
  write(olderShell);
  assert.equal(load(chromiumFake).browserExecutable(), olderShell);

  // 4. Without PLAYWRIGHT_BROWSERS_PATH the cache root is derived from the reported path:
  //    <root>/chromium-<rev>/<os-bundle>/<binary>, so the root is three levels up.
  //    The full Chromium here is a different revision than the installed shell.
  write(join(root, `chromium_headless_shell-${revision}`, 'chrome-linux64',
    'chrome-headless-shell'));
  write(join(root, 'chromium-999', 'chrome-linux64', 'chrome'));
  const reported = {executablePath: () => join(root, 'chromium-999', 'chrome-linux64', 'chrome')};
  delete process.env.PLAYWRIGHT_BROWSERS_PATH;
  assert.equal(load(reported).browserExecutable(),
    join(root, `chromium_headless_shell-${revision}`, 'chrome-linux64', 'chrome-headless-shell'));
  process.env.PLAYWRIGHT_BROWSERS_PATH = root;

  // 5. Full Chromium present beats the shell; its directory is searched before the
  //    default cache, so the shell beside it is found even when PLAYWRIGHT_BROWSERS_PATH
  //    names a root that holds neither.
  write(full);
  assert.equal(load(chromiumFake).browserExecutable(), full);
  // Even with a PLAYWRIGHT_BROWSERS_PATH that holds nothing, the shell beside the reported
  // full Chromium is reached through the derived cache root (not the reported path itself).
  process.env.PLAYWRIGHT_BROWSERS_PATH = join(tmpdir(), 'oc30r3-empty-root');
  assert.equal(load({executablePath: () => join(root, `chromium-${revision}`, 'chrome-linux64',
    'chrome')}).browserExecutable(), full);
  process.env.PLAYWRIGHT_BROWSERS_PATH = root;

  // 6. Nothing found: the error lists the override and the roots, never Firefox.
  rmSync(full);
  rmSync(join(root, `chromium_headless_shell-${revision}`), {recursive: true});
  rmSync(join(root, 'chromium_headless_shell-1000'), {recursive: true});
  const error = (() => { try { load(chromiumFake).browserExecutable(); } catch (e) { return e; } })();
  assert.match(error.message, /installed_browser_required/);
  assert.match(error.message, /PLAYWRIGHT_EXECUTABLE_PATH/);
  assert.match(error.message, /--only-shell chromium/);
  assert.ok(error.message.includes(root), 'searched paths name the browsers root');
  assert.doesNotMatch(error.message, /firefox/i);
  console.log('PASS browser lookup: override, only-shell (bundled/official layout), '
    + 'revision fallback, full, missing');
} finally {
  Module._resolveFilename = originalResolve;
  delete process.env.PLAYWRIGHT_BROWSERS_PATH;
  delete process.env.PLAYWRIGHT_EXECUTABLE_PATH;
  rmSync(fakeModule, {force: true});
  rmSync(root, {recursive: true, force: true});
}