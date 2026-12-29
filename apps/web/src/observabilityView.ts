// Pure presentation helpers for the observability dashboard.
// The types mirror backend/src/interview_agent/api/observability_routes.py:
// nothing is invented here, and every helper is deterministic (no clock, no fetch).

export type TraceStatus = 'ok' | 'error';

export interface TraceSummary {
  trace_id: string;
  start_ms: number;
  end_ms: number;
  duration_ms: number;
  spans: number;
  status: TraceStatus;
  error_count: number;
  stages: string[];
  event_names: string[];
  session_id: string | null;
}

export interface TraceSpan {
  event_name?: string;
  stage?: string | null;
  timestamp?: string;
  start_ms: number;
  end_ms: number;
  duration_ms: number;
  status?: string;
  reason_code?: string | null;
  trace_id: string;
  span_id: string;
  parent_span_id: string | null;
  // v1.0 span attributes (all optional: an older record may omit them).
  prompt_id?: string;
  prompt_version?: number;
  prompt_sha256?: string;
  tool_name?: string;
  tool_arg_keys?: string[];
  model?: string;
  input_tokens?: number;
  output_tokens?: number;
  cost_nano?: number;
  repair_attempt?: number;
  context_bytes?: number;
  user_id?: string;
  session_id?: string;
  // Added by the detail route.
  offset_ms?: number;
}

export interface TraceList {
  trace_enabled: boolean;
  items: TraceSummary[];
}

export interface TraceDetail {
  trace: TraceSummary;
  spans: TraceSpan[];
}

export interface ModelUsage {
  model: string;
  calls: number;
  succeeded: number;
  avg_latency_ms: number | null;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  avg_tokens: number | null;
  total_cost_nano: number;
}

export interface PromptInfo {
  prompt_id: string;
  version: number;
  sha256: string;
  description: string;
}

export interface UsageView {
  summary: {
    total_calls: number;
    succeeded: number;
    failed: number;
    known_calls: number;
    unknown_calls: number;
    total_tokens: number;
    total_cost_nano: number;
    total_cost_cny: number;
  };
  by_model: ModelUsage[];
  prompts: PromptInfo[];
}

export interface WaterfallRow {
  span: TraceSpan;
  depth: number;
  leftPct: number;
  widthPct: number;
}

export interface TimelineTick {
  ms: number;
  pct: number;
  label: string;
}

// A very short span still has to be visible and clickable.
export const MIN_WIDTH_PCT = 2;
const MAX_TICKS = 6;
const TICK_STEPS_MS = [250, 500, 1000, 2000, 5000, 10_000, 15_000, 30_000, 60_000, 120_000,
  300_000, 600_000];

const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));
const finite = (value: unknown, fallback = 0) =>
  typeof value === 'number' && Number.isFinite(value) ? value : fallback;

/** The span's start relative to the trace origin (the API sends offset_ms). */
export function spanOffset(span: TraceSpan): number {
  return Math.max(0, finite(span.offset_ms, finite(span.start_ms)));
}

/**
 * Rows in start order with a parent-derived indent.
 * A span whose parent is missing (orphan) starts a tree; a parent cycle is cut by
 * visiting every span at most once, so the walk always terminates.
 */
export function buildWaterfallRows(spans: TraceSpan[], totalDurationMs: number): WaterfallRow[] {
  const rows = [...(spans ?? [])].sort((a, b) =>
    spanOffset(a) - spanOffset(b) || finite(a.duration_ms) - finite(b.duration_ms)
    || String(a.span_id).localeCompare(String(b.span_id)));
  const byId = new Map(rows.map(row => [row.span_id, row]));
  const children = new Map<string, TraceSpan[]>();
  const roots: TraceSpan[] = [];
  for (const row of rows) {
    const parent = row.parent_span_id;
    if (parent && parent !== row.span_id && byId.has(parent)) {
      children.set(parent, [...(children.get(parent) ?? []), row]);
    } else {
      roots.push(row);
    }
  }
  const depth = new Map<string, number>();
  const order: TraceSpan[] = [];
  const queue = [...roots].sort((a, b) => spanOffset(a) - spanOffset(b));
  for (const root of queue) depth.set(root.span_id, 0);
  while (queue.length) {
    const row = queue.shift() as TraceSpan;
    if (order.includes(row)) continue; // cycle guard: each span is emitted once
    order.push(row);
    const level = depth.get(row.span_id) ?? 0;
    for (const child of children.get(row.span_id) ?? []) {
      if (depth.has(child.span_id)) continue; // already placed: a cycle edge, not a tree edge
      depth.set(child.span_id, level + 1);
      queue.push(child);
    }
  }
  for (const row of rows) {
    if (!depth.has(row.span_id)) { // defensive: anything the walk could not reach is a root
      depth.set(row.span_id, 0);
      order.push(row);
    }
  }
  const total = Math.max(1, finite(totalDurationMs),
    ...rows.map(row => spanOffset(row) + Math.max(0, finite(row.duration_ms))));
  return order.map(span => {
    let leftPct = clamp(spanOffset(span) / total * 100, 0, 100);
    const rawWidth = Math.max(0, finite(span.duration_ms)) / total * 100;
    let widthPct = Math.max(rawWidth, MIN_WIDTH_PCT);
    if (leftPct + widthPct > 100) {
      // Both rules must hold: a span at the right edge moves its start left by the
      // minimum it needs, rather than becoming invisible or leaving the track.
      leftPct = Math.max(0, 100 - widthPct);
      widthPct = Math.min(widthPct, 100 - leftPct);
    }
    return {span, depth: depth.get(span.span_id) ?? 0,
            leftPct: Math.round(leftPct * 100) / 100, widthPct: Math.round(widthPct * 100) / 100};
  });
}

/** Even 0-based ticks with a human label, at most six of them. */
export function buildTimelineTicks(totalDurationMs: number): TimelineTick[] {
  if (!(finite(totalDurationMs) > 0)) return [{ms: 0, pct: 0, label: '0s'}];
  const total = finite(totalDurationMs);
  const step = TICK_STEPS_MS.find(value => total / value <= MAX_TICKS)
    ?? Math.ceil(total / MAX_TICKS / 60_000) * 60_000;
  const ticks: TimelineTick[] = [];
  for (let ms = 0; ms <= total; ms += step) {
    ticks.push({ms, pct: Math.round(ms / total * 10000) / 100, label: formatTick(ms)});
  }
  if (ticks[ticks.length - 1].ms < total) {
    ticks.push({ms: total, pct: 100, label: formatTick(total)});
  }
  return ticks;
}

function formatTick(ms: number): string {
  if (ms === 0) return '0s';
  if (ms % 60_000 === 0) return `${ms / 60_000}m`;
  if (ms % 1000 === 0) return `${ms / 1000}s`;
  return `${(ms / 1000).toFixed(1)}s`;
}

export function formatDurationMs(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  if (value < 1000) return `${Math.round(value)} ms`;
  if (value < 60_000) return `${(value / 1000).toFixed(1)} s`;
  const minutes = Math.floor(value / 60_000);
  const seconds = Math.round((value % 60_000) / 1000);
  return `${minutes} m ${String(seconds).padStart(2, '0')} s`;
}

export function formatCostCny(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  if (value === 0) return '¥0';
  if (value >= 1) return `¥${value.toFixed(2)}`;
  if (value >= 0.01) return `¥${value.toFixed(3)}`;
  return `¥${value.toFixed(4)}`;
}

export function costFromNano(nano: number | null | undefined): number | null {
  return typeof nano === 'number' && Number.isFinite(nano) ? nano / 1_000_000_000 : null;
}

export function formatTokens(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  return Math.round(value).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

/** The share of calls that ended abnormally, as a percentage string. */
export function abnormalShare(summary: UsageView['summary'] | null | undefined): string {
  if (!summary || !summary.total_calls) return '0%';
  const abnormal = summary.failed + summary.unknown_calls;
  return `${(abnormal / summary.total_calls * 100).toFixed(1)}%`;
}
