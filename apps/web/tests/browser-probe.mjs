/* Real-entry browser probe for the OC-30R2 session entry; launches nothing.
 *
 *   node apps/web/tests/browser-probe.mjs
 *
 * It imports the repository's own browser module (the same one the three Playwright
 * scripts use), so a broken export or import path fails here instead of being masked by a
 * temporary copy. Prints one JSON line: {ok, executable} or {ok:false, error}; exit 0
 * means the probe itself ran, which is what the runner distinguishes from a node failure.
 */
const result = await import('./browser.mts')
  .then(module => ({ok: true, executable: module.browserExecutable()}))
  .catch(error => ({ok: false, error: `${error?.name}: ${error?.message ?? error}`}));
console.log(JSON.stringify(result));