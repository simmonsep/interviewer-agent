// Shared browser entry for the main-chain Playwright scripts.
// The lookup (override, Windows/Linux installs, pinned Chromium, headless-shell-only
// install under PLAYWRIGHT_BROWSERS_PATH) lives in browser.cjs so the same code runs
// under the pinned Node and is covered by an offline test. A missing browser fails
// here, before any page opens, with the searched paths and the override name.
import lookup from './browser.cjs';

export const browserPathVariable = 'PLAYWRIGHT_EXECUTABLE_PATH';
export const browsersPathVariable = 'PLAYWRIGHT_BROWSERS_PATH';

export function browserExecutable(): string | undefined {
  return lookup.browserExecutable();
}