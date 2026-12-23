/* Find the Chromium family binary for the main-chain browser scripts.
 *
 * Order: PLAYWRIGHT_EXECUTABLE_PATH (validated) -> the full Chromium path
 * `chromium.executablePath()` reports for the pinned @playwright/test -> a
 * headless-shell-only install (`playwright install --only-shell chromium`) -> a
 * Windows/Linux system install, used only when the Playwright registry is unavailable.
 *
 * The shell lives at the revision `chromium.executablePath()` reports, so no registry
 * text is parsed: its parent's parent is `<root>/chromium-<rev>`, and the shell is
 * `<root>/chromium_headless_shell-<rev>/<os-bundle>/chrome-headless-shell`. `<root>` is
 * PLAYWRIGHT_BROWSERS_PATH when set, otherwise the parent directory of the reported path.
 *
 * The official Linux archives keep the shell in `chrome-headless-shell-linux64/`, while
 * Playwright's multi-browser layout uses `chrome-linux64/`; both are tried. Only the
 * Chromium family is covered; Firefox uses a different registry layout.
 */
const {existsSync, readdirSync, statSync} = require('node:fs');
const {homedir} = require('node:os');
const {dirname, join} = require('node:path');
const {chromium} = require('@playwright/test');

const browserPathVariable = 'PLAYWRIGHT_EXECUTABLE_PATH';
const browsersPathVariable = 'PLAYWRIGHT_BROWSERS_PATH';

const candidates = [
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  '/usr/bin/google-chrome',
  '/usr/bin/google-chrome-stable',
  '/usr/bin/chromium',
  '/usr/bin/chromium-browser',
  '/snap/bin/chromium',
  '/usr/bin/microsoft-edge',
  '/usr/bin/microsoft-edge-stable',
];

// Playwright keeps each install at "<browser>-<revision>/<os-bundle>/<binary>".
// `shellDirs.bundled` is Playwright's layout; `shellDirs.official` is the upstream
// archive layout.
const layouts = {
  linux: {bundled: 'chrome-linux64', official: 'chrome-headless-shell-linux64',
    binary: 'chrome-headless-shell'},
  win32: {bundled: 'chrome-win64', official: 'chrome-headless-shell-win64',
    binary: 'chrome-headless-shell.exe'},
  darwin: {bundled: 'chrome-headless-shell-mac-arm64',
    official: 'chrome-headless-shell-mac-arm64', binary: 'chrome-headless-shell'},
};

function isFile(path) {
  if (!path) return false;
  try {
    return statSync(path).isFile();
  } catch {
    return false;
  }
}

function defaultRoots() {
  if (process.platform === 'win32') {
    const local = process.env.LOCALAPPDATA;
    return local ? [join(local, 'ms-playwright')] : [];
  }
  if (process.platform === 'darwin') return [join(homedir(), 'Library/Caches/ms-playwright')];
  return [join(homedir(), '.cache/ms-playwright')];
}

function roots(fullPath) {
  // PLAYWRIGHT_BROWSERS_PATH wins; the cache root that holds the full Chromium is next
  // best (<root>/chromium-<rev>/<os-bundle>/<binary>, so the root is three levels up);
  // the per-platform default cache is the last resort.
  const found = [];
  const override = process.env[browsersPathVariable]?.trim();
  if (override) found.push(override);
  if (fullPath) found.push(dirname(dirname(dirname(fullPath))));
  for (const root of defaultRoots()) found.push(root);
  return [...new Set(found)];
}

function layoutCandidates() {
  const layout = layouts[process.platform];
  if (!layout) return [];
  const dirs = [...new Set([layout.bundled, layout.official])];
  return dirs.map(dir => ({dir, binary: layout.binary}));
}

function shellRevisions(root) {
  // FS layout only: every installed chromium_headless_shell-<rev>, newest first.
  try {
    return readdirSync(root)
      .filter(name => /^chromium_headless_shell-\d+$/.test(name))
      .sort((a, b) => Number(b.split('-').at(-1)) - Number(a.split('-').at(-1)));
  } catch {
    return [];
  }
}

function missing(searched) {
  return new Error(`installed_browser_required: no browser found at ${searched.join(', ')}; `
    + `set ${browserPathVariable}=/path/to/chrome or run `
    + `pnpm --dir apps/web exec playwright install --only-shell chromium`);
}

function browserExecutable() {
  const override = process.env[browserPathVariable]?.trim();
  if (override) {
    if (!isFile(override)) {
      throw new Error(`installed_browser_required: ${browserPathVariable}=${override} does not exist`);
    }
    return override;
  }
  let bundled;
  try {
    bundled = chromium.executablePath();
  } catch {
    bundled = undefined;
  }
  const searched = [];
  if (bundled !== undefined) {
    // The Playwright install is the pinned, reproducible browser: use it first.
    if (isFile(bundled)) return bundled;
    searched.push(bundled);
    for (const root of roots(bundled)) {
      for (const layout of layoutCandidates()) {
        // Revisions come from installed directories; nothing is derived from error text.
        for (const name of shellRevisions(root)) {
          const shell = join(root, name, layout.dir, layout.binary);
          searched.push(shell);
          if (isFile(shell)) return shell;
        }
        searched.push(join(root, 'chromium_headless_shell-<rev>', layout.dir, layout.binary));
      }
    }
  }
  // A system browser is a fallback only when no browsers root was pinned explicitly:
  // an explicit PLAYWRIGHT_BROWSERS_PATH must never silently resolve to the OS install,
  // while an ordinary dev machine without Playwright browsers keeps working.
  if (bundled === undefined || !process.env[browsersPathVariable]?.trim()) {
    const installed = candidates.find(isFile);
    if (installed) return installed;
  }
  throw missing([...new Set([...searched, ...(bundled === undefined ? candidates : [])])]);
}

module.exports = {browserPathVariable, browsersPathVariable, browserExecutable};
