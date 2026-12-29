"""Read-only observability queries: this account's traces and its ledger usage.

Every route requires a signed-in principal and is scoped to that account:
traces are filtered by the span's ``user_id`` attribute (an unattributed span is
never shown to anyone), and usage is limited to ledger calls whose operation
belongs to this user. No route writes anything.
"""
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Query, Request

from interview_agent import observability
from interview_agent.api.dependencies import PrincipalDep, errors
from interview_agent.storage.errors import ApiError

TRACE_LIMIT_MAX = 100
# Same operation-id sources that appear in app.model_http_calls, each joined to
# the account that owns it.
OWNED_OPERATIONS = '''
    SELECT r.id FROM app.career_interview_runs r
      JOIN app.career_goals g ON g.id = r.goal_id WHERE g.user_id = %(user)s
    UNION SELECT p.id FROM app.career_interview_preparations p
      JOIN app.career_goals g ON g.id = p.goal_id WHERE g.user_id = %(user)s
    UNION SELECT o.id FROM app.operations o WHERE o.user_id = %(user)s
    UNION SELECT rr.id FROM app.career_research_runs rr
      JOIN app.career_goals g ON g.id = rr.goal_id WHERE g.user_id = %(user)s
    UNION SELECT st.id FROM app.career_steps st
      JOIN app.career_goals g ON g.id = st.goal_id WHERE g.user_id = %(user)s
'''


def trace_directory() -> Path:
    tracer = observability.current()
    path = getattr(tracer, 'path', None)
    return Path(path).parent if path else observability.directory_from_env()


def trace_enabled() -> bool:
    return bool(getattr(observability.current(), 'enabled', False))


def _start_ms(row) -> int:
    if isinstance(row.get('start_ms'), int):
        return row['start_ms']
    try:
        stamp = datetime.fromisoformat(str(row.get('timestamp') or ''))
        return int(stamp.timestamp() * 1000)
    except ValueError:
        return 0


def _end_ms(row) -> int:
    if isinstance(row.get('end_ms'), int):
        return row['end_ms']
    duration = row.get('duration_ms')
    return _start_ms(row) + int(duration) if isinstance(duration, (int, float)) else _start_ms(row)


def user_traces(user_id: str):
    """Every span this user produced, newest trace first; unreadable lines are skipped."""
    rows, _bad = observability.load(trace_directory())
    owned = [row for row in rows if str(row.get('user_id') or '') == str(user_id)]
    traces: dict[str, list] = {}
    for row in owned:
        trace_id = str(row.get('trace_id') or '')
        if trace_id:
            traces.setdefault(trace_id, []).append(row)
    summaries = []
    for trace_id, spans in traces.items():
        spans.sort(key=lambda item: (_start_ms(item), str(item.get('span_id') or '')))
        start = _start_ms(spans[0])
        end = max(_end_ms(item) for item in spans)
        summaries.append({
            'trace_id': trace_id, 'start_ms': start, 'end_ms': end,
            'duration_ms': round(end - start, 3), 'spans': len(spans),
            'status': 'error' if any(item.get('status') == 'error' for item in spans) else 'ok',
            'error_count': sum(1 for item in spans if item.get('status') == 'error'),
            'stages': sorted({str(item.get('stage')) for item in spans if item.get('stage')}),
            'event_names': sorted({str(item.get('event_name')) for item in spans if item.get('event_name')}),
            'session_id': next((item.get('session_id') for item in spans if item.get('session_id')), None),
        })
    summaries.sort(key=lambda item: (-item['start_ms'], item['trace_id']))
    return summaries, {trace_id: spans for trace_id, spans in traces.items()}


def routes():
    router = APIRouter(prefix='/api/observability')

    @router.get('/traces', responses=errors(401))
    async def traces(request: Request, user: PrincipalDep,
                     limit: int = Query(default=30, ge=1, le=TRACE_LIMIT_MAX),
                     status: Literal['all', 'ok', 'error'] = 'all'):
        summaries, _ = user_traces(user.user_id)
        if status != 'all':
            summaries = [item for item in summaries if item['status'] == status]
        return {'trace_enabled': trace_enabled(), 'items': summaries[:limit]}

    @router.get('/traces/{trace_id}', responses=errors(401, 404))
    async def trace_detail(trace_id: str, request: Request, user: PrincipalDep):
        summaries, spans_by_trace = user_traces(user.user_id)
        summary = next((item for item in summaries if item['trace_id'] == trace_id), None)
        if summary is None:
            # Someone else's trace and a missing one answer the same way.
            raise ApiError('resource_unavailable', 404)
        origin = summary['start_ms']
        spans = [{**span, 'offset_ms': _start_ms(span) - origin,
                  'duration_ms': round(_end_ms(span) - _start_ms(span), 3)}
                 for span in spans_by_trace[trace_id]]
        return {'trace': summary, 'spans': spans}

    @router.get('/usage', responses=errors(401))
    async def usage(request: Request, user: PrincipalDep):
        from interview_agent.prompts.registry import list_prompts
        async with request.app.state.pool.connection() as conn:
            rows = (await (await conn.execute(
                f'''SELECT c.authorization_id, c.state, c.accounted_nano, c.raw_usage,
                        c.http_status, c.response_model, c.created_at, c.settled_at
                    FROM app.model_http_calls c
                    WHERE c.operation_id IN ({OWNED_OPERATIONS})''',
                {'user': user.user_id})).fetchall())
        calls = len(rows)
        known = [row for row in rows if row['state'] == 'KNOWN']
        succeeded = [row for row in rows if row['state'] == 'KNOWN' and row['http_status'] == 200]
        tokens = sum(int((row['raw_usage'] or {}).get('total_tokens') or 0) for row in known)
        cost = sum(int(row['accounted_nano'] or 0) for row in known)
        groups: dict[str, list] = {}
        for row in known:
            groups.setdefault(str(row['response_model'] or 'unknown'), []).append(row)

        def percentile(values, share):
            if not values:
                return None
            ordered = sorted(values)
            index = min(len(ordered) - 1, max(0, round(share * (len(ordered) - 1))))
            return ordered[index]

        by_model = []
        for name, group in sorted(groups.items()):
            latencies = [round((row['settled_at'] - row['created_at']).total_seconds() * 1000, 1)
                         for row in group if row['settled_at'] is not None]
            group_tokens = [int((row['raw_usage'] or {}).get('total_tokens') or 0) for row in group]
            by_model.append({
                'model': name, 'calls': len(group),
                'succeeded': sum(1 for row in group if row['http_status'] == 200),
                'avg_latency_ms': round(sum(latencies) / len(latencies), 1) if latencies else None,
                'p50_latency_ms': percentile(latencies, 0.5),
                'p95_latency_ms': percentile(latencies, 0.95),
                'avg_tokens': round(sum(group_tokens) / len(group_tokens), 1) if group_tokens else None,
                'total_cost_nano': sum(int(row['accounted_nano'] or 0) for row in group),
            })
        return {
            'summary': {'total_calls': calls, 'succeeded': len(succeeded),
                        'failed': calls - len(succeeded), 'known_calls': len(known),
                        'unknown_calls': calls - len(known), 'total_tokens': tokens,
                        'total_cost_nano': cost, 'total_cost_cny': round(cost / 1_000_000_000, 6)},
            'by_model': by_model,
            'prompts': [{'prompt_id': spec.prompt_id, 'version': spec.version,
                         'sha256': spec.sha256, 'description': spec.description}
                        for spec in list_prompts()],
        }

    return router
