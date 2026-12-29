// Offline contract test of the pure observability helpers (no browser, no model).
//   node apps/web/tests/observability-view.test.mts
import assert from 'node:assert/strict';
import {
  MIN_WIDTH_PCT, abnormalShare, buildTimelineTicks, buildWaterfallRows, costFromNano,
  formatCostCny, formatDurationMs, formatTokens, type TraceSpan,
} from '../src/observabilityView.ts';

const span = (id: string, parent: string | null, offset: number, duration: number): TraceSpan => ({
  span_id: id, parent_span_id: parent, trace_id: 'a'.repeat(32),
  start_ms: 1000 + offset, end_ms: 1000 + offset + duration, duration_ms: duration,
  offset_ms: offset, event_name: `event.${id}`, stage: 'interview', status: 'ok',
});

// 1. Parent/child indentation follows parent_span_id, not input order.
const rows = buildWaterfallRows([
  span('child', 'root', 20, 30),
  span('root', null, 0, 100),
  span('grandchild', 'child', 25, 5),
], 100);
assert.deepEqual(rows.map(row => row.span.span_id), ['root', 'child', 'grandchild']);
assert.deepEqual(rows.map(row => row.depth), [0, 1, 2]);

// 2. An orphan is a root (no crash, no negative depth); a cycle is cut.
const degraded = buildWaterfallRows([
  span('orphan', 'missing-parent', 10, 10),
  span('cycle-a', 'cycle-b', 0, 5),
  span('cycle-b', 'cycle-a', 2, 5),
], 50);
assert.equal(degraded.find(row => row.span.span_id === 'orphan')?.depth, 0);
assert.equal(degraded.length, 3); // every span appears exactly once despite the cycle
assert.equal(new Set(degraded.map(row => row.span.span_id)).size, 3);

// 3. Widths: a tiny span keeps the minimum, and nothing leaves the track.
const tiny = buildWaterfallRows([span('short', null, 990, 1)], 1000);
assert.equal(tiny[0].widthPct, MIN_WIDTH_PCT);
// At the right edge the start moves left by exactly what the minimum needs.
assert.equal(tiny[0].leftPct, 100 - MIN_WIDTH_PCT);
assert.ok(tiny[0].leftPct + tiny[0].widthPct <= 100);
const late = buildWaterfallRows([span('late', null, 995, 500)], 1000);
assert.ok(late[0].leftPct + late[0].widthPct <= 100);
const normal = buildWaterfallRows([span('half', null, 250, 500)], 1000);
assert.equal(normal[0].leftPct, 25);
assert.equal(normal[0].widthPct, 50);
// A zero/invalid total does not divide by zero.
assert.ok(buildWaterfallRows([span('x', null, 0, 0)], 0)[0].widthPct >= MIN_WIDTH_PCT);

// 4. Ticks are even, start at 0 and stay bounded in count.
const ticks = buildTimelineTicks(12_000);
assert.equal(ticks[0].ms, 0);
assert.ok(ticks.length <= 7, ticks.length);
assert.equal(ticks[ticks.length - 1].ms, 12_000);
assert.ok(ticks.every((tick, index) => index === 0 || tick.ms > ticks[index - 1].ms));
const long = buildTimelineTicks(130_000);
assert.ok(long.length <= 7 && long[long.length - 1].pct === 100);
assert.deepEqual(buildTimelineTicks(0).map(tick => tick.ms), [0]);

// 5. Deterministic formatting.
assert.equal(formatDurationMs(850), '850 ms');
assert.equal(formatDurationMs(1234), '1.2 s');
assert.equal(formatDurationMs(65_000), '1 m 05 s');
assert.equal(formatDurationMs(null), '—');
assert.equal(formatCostCny(0), '¥0');
assert.equal(formatCostCny(0.1234), '¥0.123');
assert.equal(formatCostCny(2.5), '¥2.50');
assert.equal(formatCostCny(0.0012), '¥0.0012');
assert.equal(formatCostCny(undefined), '—');
assert.equal(costFromNano(1_230_000_000), 1.23);
assert.equal(costFromNano(null), null);
assert.equal(formatTokens(1234567), '1,234,567');
assert.equal(formatTokens(null), '—');
assert.equal(abnormalShare({total_calls: 4, succeeded: 3, failed: 1, known_calls: 4,
  unknown_calls: 0, total_tokens: 0, total_cost_nano: 0, total_cost_cny: 0}), '25.0%');
assert.equal(abnormalShare(null), '0%');

console.log('PASS observability view: indent, degrade, bounds, ticks, format');
