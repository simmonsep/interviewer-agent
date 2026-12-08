"""Reproducible 1-vs-2 interview Worker benchmark on the isolated test services.

The benchmark deliberately uses the product path, not a simulator:

* synthetic account/goal/session rows are created through the normal API;
* the existing ``OutboxDispatcher`` publishes only this run's goals;
* the existing ``interviews.worker.worker_for`` consumes the existing
  ``QueueTransport`` stream with the scripted provider;
* throughput and latency are derived from persisted ``career_interview_runs``
  and ``career_interview_events`` rows, with claim/commit timestamps observed
  by a thin repository wrapper.

It never calls a real model and never writes to a development database.  The
report is evidence for a later trusted runner; it is not a capacity promise.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import platform
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

REPORT_SCHEMA = 'interview-worker-benchmark-v1'
STREAM_TEMPLATE = 'py-interview:test:{nonce}:jobs:v1:interviews'
DEFAULT_MAX_QUESTIONS = 2
DEFAULT_SESSIONS = 4
TERMINAL_RUN_STATUSES = {'SUCCEEDED', 'FAILED', 'CANCELLED', 'WAITING_CREDENTIALS'}
SYNTHETIC_ANSWERS = (
    '不知道，只加 volatile，没有考虑复合操作的原子性。',
    '我会把检查与更新放进同一个原子操作，并说明验证边界。',
)


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def jsonable(value):
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, 'isoformat') and not isinstance(value, str):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def stream_for(nonce):
    if len(nonce) != 32 or any(character not in '0123456789abcdef' for character in nonce):
        raise ValueError('benchmark_nonce_must_be_32_hex_characters')
    return STREAM_TEMPLATE.format(nonce=nonce)


def _database(config):
    return getattr(config, 'database', config)


def validate_services(api, worker, owner):
    """Fail before creating rows when the configs are not the isolated pair."""
    if api.mode != 'test' or worker.mode != 'test':
        raise ValueError('benchmark_requires_test_mode')
    database = _database(api)
    if database.dbname != 'py_interview_test' or worker.database.dbname != 'py_interview_test':
        raise ValueError('benchmark_requires_py_interview_test')
    if (database.host, database.port) != (worker.database.host, worker.database.port):
        raise ValueError('benchmark_api_and_worker_database_mismatch')
    if _database(owner).dbname != database.dbname or (_database(owner).host, _database(owner).port) != (database.host, database.port):
        raise ValueError('benchmark_owner_database_mismatch')
    if worker.redis.db != 1:
        raise ValueError('benchmark_requires_test_redis_db_1')


def percentile(values, fraction):
    ordered = sorted(float(value) for value in values if value is not None)
    if not ordered:
        return None
    rank = (len(ordered) - 1) * fraction
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (rank - lower)


def _stats(values):
    values = [value for value in values if value is not None]
    return {'count': len(values), 'p50': percentile(values, 0.5),
            'p95': percentile(values, 0.95), 'max': max(values) if values else None}


def aggregate_runs(runs, *, wall_seconds, workers):
    """Pure aggregation so the report shape can be tested without PG/Redis."""
    statuses = Counter(row.get('status') for row in runs)
    completed = statuses.get('SUCCEEDED', 0)
    return {
        'workers': workers,
        'expected_runs': len(runs),
        'completed_runs': completed,
        'failed_runs': len(runs) - completed,
        'status_counts': dict(sorted(statuses.items())),
        'wall_seconds': round(wall_seconds, 6),
        'throughput_runs_per_second': round(completed / wall_seconds, 6) if wall_seconds > 0 else None,
        'queue_wait_ms': _stats([row.get('queue_wait_ms') for row in runs]),
        'claim_ms': _stats([row.get('claim_ms') for row in runs]),
        'execution_ms': _stats([row.get('execution_ms') for row in runs]),
        'commit_ms': _stats([row.get('commit_ms') for row in runs]),
        'end_to_end_ms': _stats([row.get('end_to_end_ms') for row in runs]),
    }


def summarize_wave(name, runs, *, wall_seconds, workers, errors=(), stalled=False,
                   backlog_runs=None, queue_pending_after=None, stream_length_after=None):
    aggregate = aggregate_runs(runs, wall_seconds=wall_seconds, workers=workers)
    return {
        'name': name,
        'workers': workers,
        'stalled': stalled,
        'worker_errors': list(errors),
        'backlog_runs': len(runs) if backlog_runs is None else backlog_runs,
        'queue_pending_after': queue_pending_after,
        'stream_length_after': stream_length_after,
        'redelivered_runs': sum(1 for row in runs if (row.get('dispatch_count') or 0) > 1),
        'max_attempt': max((row.get('attempt') or 0 for row in runs), default=0),
        'expected_runs': aggregate['expected_runs'],
        'completed_runs': aggregate['completed_runs'],
        'failed_runs': aggregate['failed_runs'],
        'status_counts': aggregate['status_counts'],
        'wall_seconds': aggregate['wall_seconds'],
        'throughput_runs_per_second': aggregate['throughput_runs_per_second'],
        'queue_wait_ms': aggregate['queue_wait_ms'],
        'claim_ms': aggregate['claim_ms'],
        'execution_ms': aggregate['execution_ms'],
        'commit_ms': aggregate['commit_ms'],
        'end_to_end_ms': aggregate['end_to_end_ms'],
        'runs': runs,
    }


def _markdown(report):
    lines = [
        '# Interview Worker runtime benchmark',
        '',
        f"- schema: `{report['schema']}`",
        f"- run: `{report['run_id']}`",
        f"- sessions per arm: `{report['scenario']['sessions']}`",
        f"- questions per session: `{report['scenario']['max_questions']}`",
        f"- provider: `{report['model']['provider']}` ({report['model']['live_http_calls']} live HTTP calls)",
        '',
        '| arm | wave | backlog | completed | wall s | runs/s | queue p50 ms | execute p50 ms | pending after | redelivered |',
        '| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |',
    ]
    for arm in report['arms']:
        for wave in arm['waves']:
            lines.append(
                '| {workers} | {name} | {backlog} | {completed} | {wall:.3f} | {rate} | {queue} | {exec:.3f} | {pending} | {redelivered} |'.format(
                    workers=arm['workers'], name=wave['name'],
                    backlog=wave['backlog_runs'], completed=wave['completed_runs'],
                    wall=wave['wall_seconds'],
                    rate=('n/a' if wave['throughput_runs_per_second'] is None
                          else f"{wave['throughput_runs_per_second']:.3f}"),
                    queue=('n/a' if wave['queue_wait_ms']['p50'] is None
                           else f"{wave['queue_wait_ms']['p50']:.1f}"),
                    exec=wave['execution_ms']['p50'] or 0,
                    pending=wave['queue_pending_after'], redelivered=wave['redelivered_runs']))
    lines += ['', f"- checks: `{json.dumps(report['checks'], ensure_ascii=False)}`",
              f"- limitations: {'; '.join(report['limitations'])}", '']
    for arm in report['arms']:
        summary = arm['summary']
        lines.append(f"- workers `{arm['workers']}`: sessions "
                     f"`{summary['sessions_completed']}/{summary['sessions_expected']}` completed, "
                     f"runs `{summary['total_runs']}`, measured wall `{summary['total_wall_seconds']:.3f}s`")
    return '\n'.join(lines)


async def _fetch_rows(config, statement, params=()):
    """One short connection per observation; no async pool crosses event loops."""
    from psycopg import AsyncConnection
    from psycopg.rows import dict_row

    async with await AsyncConnection.connect(_database(config).conninfo(), row_factory=dict_row) as conn:
        return await (await conn.execute(statement, params)).fetchall()


async def _run_rows(conn, run_ids):
    if not run_ids:
        return []
    return await (await conn.execute(
        'SELECT id,session_id,status,error_code,attempt,fencing_token,dispatch_count,origin,'
        'model_requests,created_at FROM app.career_interview_runs '
        'WHERE id=ANY(%s::uuid[]) ORDER BY created_at,id', (list(run_ids),))).fetchall()


async def _delete_user(owner, user_id):
    from psycopg import AsyncConnection

    async with await AsyncConnection.connect(_database(owner).conninfo()) as conn:
        await conn.execute('DELETE FROM auth.users WHERE id=%s', (user_id,))


async def _drain(worker, goal_ids, stream, expected_run_ids, workers, timings, *, max_seconds=180):
    """Consume only this arm's stream; return wall time, errors, stall and drain evidence."""
    if not expected_run_ids:
        # Nothing was drained, so there is no queue sample to report (not "zero pending").
        return {'wall_seconds': 0.0, 'errors': [], 'stalled': False, 'backlog_runs': 0,
                'queue_pending_after': None, 'stream_length_after': None}
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool
    from interview_agent.interviews.repository import InterviewRepository
    from interview_agent.interviews.worker import worker_for
    from interview_agent.worker.queue import OutboxDispatcher, QueueTransport

    class TimedRepository(InterviewRepository):
        async def claim(self, message, lease_seconds=30):
            started = time.perf_counter()
            claim = await super().claim(message, lease_seconds)
            if claim is not None:
                record = timings.setdefault(message.operation_id, {})
                record['claimed_at'] = started
                record['claim_ms'] = (time.perf_counter() - started) * 1000
            return claim

        async def complete(self, claim):
            started = time.perf_counter()
            committed = await super().complete(claim)
            if committed:
                record = timings.setdefault(claim.message.operation_id, {})
                record['finished_at'] = time.perf_counter()
                record['commit_ms'] = (time.perf_counter() - started) * 1000
            return committed

        async def fail_assessment(self, claim, **kwargs):
            started = time.perf_counter()
            failed = await super().fail_assessment(claim, **kwargs)
            if failed:
                record = timings.setdefault(claim.message.operation_id, {})
                record['finished_at'] = time.perf_counter()
                record['commit_ms'] = (time.perf_counter() - started) * 1000
            return failed

    pool = AsyncConnectionPool(worker.database.conninfo(), open=False, min_size=1, max_size=max(4, workers),
                               timeout=5, kwargs={'row_factory': dict_row})
    redis = worker.redis.connect()
    dispatcher = OutboxDispatcher(TimedRepository(pool), QueueTransport(redis, stream))
    consumers = [worker_for(TimedRepository(pool), QueueTransport(redis, stream), provider='scripted')
                 for _ in range(workers)]
    errors = []
    queue_pending = stream_length = None
    started = time.perf_counter()
    last_progress = started
    last_dispatch = 0.0
    stalled = False
    try:
        await pool.open(wait=True, timeout=8)
        await redis.ping()
        while True:
            now = time.perf_counter()
            if now - last_dispatch >= 1.0:
                for goal_id in goal_ids:
                    try:
                        await dispatcher.dispatch(worker.recovery_seconds, goal_id=goal_id)
                    except Exception as error:  # noqa: BLE001 - recorded, not hidden
                        errors.append({'stage': 'dispatch', 'error': type(error).__name__, 'message': str(error)[:200]})
                last_dispatch = now

            outcomes = await asyncio.gather(*(consumer.once() for consumer in consumers), return_exceptions=True)
            activity = False
            for outcome in outcomes:
                if isinstance(outcome, Exception):
                    errors.append({'stage': 'worker', 'error': type(outcome).__name__, 'message': str(outcome)[:200]})
                elif outcome:
                    activity = True

            async with pool.connection() as conn:
                rows = await _run_rows(conn, expected_run_ids)
            if (len(rows) == len(expected_run_ids)
                    and all(row['status'] in TERMINAL_RUN_STATUSES for row in rows)):
                break
            if activity:
                last_progress = time.perf_counter()
            elapsed = time.perf_counter() - started
            if elapsed > max_seconds:
                stalled = True
                break
            # A lost/never-published message may need the outbox recovery window before retry.
            if time.perf_counter() - last_progress > max(5.0, worker.recovery_seconds + 2.0):
                stalled = True
                break
            await asyncio.sleep(0.05)
        try:
            pending = await redis.xpending(stream, QueueTransport.group)
            queue_pending = int(pending.get('pending', 0)) if isinstance(pending, dict) else 0
            # A drained stream keeps its entries (unread and history alike), so length is
            # evidence only when it is read after the drain; the benchmark deletes this
            # per-arm stream in ``finally`` and never treats a non-zero length as backlog.
            stream_length = int(await redis.xlen(stream))
        except Exception as error:  # noqa: BLE001 - drain evidence is reported, not fatal
            errors.append({'stage': 'drain', 'error': type(error).__name__, 'message': str(error)[:200]})
    finally:
        try:
            await redis.delete(stream)
        finally:
            await redis.aclose()
            await pool.close()
    return {'wall_seconds': time.perf_counter() - started, 'errors': errors, 'stalled': stalled,
            'backlog_runs': len(expected_run_ids), 'queue_pending_after': queue_pending,
            'stream_length_after': stream_length}


def _fetch(settings, statement, params=()):
    return asyncio.run(_fetch_rows(settings, statement, params), loop_factory=asyncio.SelectorEventLoop)


def _latest_run(settings, session_id):
    rows = _fetch(settings, 'SELECT id FROM app.career_interview_runs WHERE session_id=%s '
                            'ORDER BY session_version DESC, created_at DESC LIMIT 1', (session_id,))
    return str(rows[0]['id']) if rows else None


def _runs_for_wave(worker, run_ids, wave, timings, enqueued_at):
    rows = _fetch(worker, 'SELECT id,session_id,status,error_code,attempt,fencing_token,dispatch_count,'
                          'origin,model_requests,created_at FROM app.career_interview_runs '
                          'WHERE id=ANY(%s::uuid[]) ORDER BY created_at,id', (list(run_ids),))
    result = []
    for row in rows:
        record = timings.get(str(row['id']), {})
        claimed = record.get('claimed_at')
        finished = record.get('finished_at')
        queue_wait = None if claimed is None else max(0.0, (claimed - enqueued_at[str(row['id'])]) * 1000)
        execution = None if claimed is None or finished is None else max(0.0, (finished - claimed) * 1000)
        end_to_end = None if finished is None else max(0.0, (finished - enqueued_at[str(row['id'])]) * 1000)
        result.append({
            'run_id': str(row['id']),
            'session_id': str(row['session_id']),
            'wave': wave,
            'status': row['status'],
            'error_code': row['error_code'],
            'attempt': row['attempt'],
            'fencing_token': row['fencing_token'],
            'dispatch_count': row['dispatch_count'],
            'origin': row['origin'],
            'model_requests': row['model_requests'],
            'queue_wait_ms': queue_wait,
            'claim_ms': record.get('claim_ms'),
            'execution_ms': execution,
            'commit_ms': record.get('commit_ms'),
            'end_to_end_ms': end_to_end,
        })
    return result


def _request(client, method, path, body=None):
    response = client.get(path) if method == 'GET' else client.post(
        path, json=body, headers={'Idempotency-Key': uuid4().hex})
    if response.status_code >= 400:
        try:
            code = response.json().get('code')
        except ValueError:
            code = None
        raise RuntimeError(f'{method} {path} failed: HTTP {response.status_code} {code or ""}'.strip())
    return response.json()


def run_arm(api, worker, client, *, sessions, max_questions, answers, workers, owner):
    """Create one synthetic arm, drain each wave before reading the next, and return its report."""
    nonce = uuid4().hex
    stream = stream_for(nonce)
    user_id = None
    timings, enqueued_at, waves, goal_ids, session_ids = {}, {}, [], [], []
    session_enqueued_at = {}
    all_runs = []
    measured_waves = []
    wave_failure = None

    def failure(name, expected, run_ids, reasons, evidence=None):
        return {
            'wave': name,
            'expected_runs': expected,
            'actual_runs': len(run_ids),
            'run_ids': [str(run_id) for run_id in run_ids],
            'reasons': reasons,
            'evidence': evidence,
        }

    def drain_wave(name, run_ids):
        nonlocal wave_failure
        expected = sessions
        if len(run_ids) != expected:
            wave_failure = failure(name, expected, run_ids, ['missing_runs'])
            return wave_failure
        drained = asyncio.run(_drain(worker, goal_ids, stream, run_ids, workers, timings),
                              loop_factory=asyncio.SelectorEventLoop)
        measured = _runs_for_wave(worker, run_ids, name, timings, enqueued_at)
        all_runs.extend(measured)
        summary = summarize_wave(
            name, measured, wall_seconds=drained['wall_seconds'], workers=workers,
            errors=drained['errors'], stalled=drained['stalled'],
            backlog_runs=drained['backlog_runs'],
            queue_pending_after=drained['queue_pending_after'],
            stream_length_after=drained['stream_length_after'])
        measured_waves.append(summary)
        reasons = []
        if drained['errors']:
            reasons.append('worker_errors')
        if drained['stalled']:
            reasons.append('stalled')
        if any(row['status'] != 'SUCCEEDED' for row in measured):
            reasons.append('run_not_succeeded')
        if drained['queue_pending_after'] not in (0, None):
            reasons.append('queue_pending')
        if reasons:
            wave_failure = failure(name, expected, run_ids, reasons, summary)
        return wave_failure

    try:
        user = _request(client, 'POST', '/api/auth/sign-up/email', {
            'name': 'Synthetic runtime benchmark', 'email': f'runtime-{nonce}@example.com',
            'password': 'Synthetic-benchmark-password-42!',
        })
        user_id = user['user']['id']
        for index in range(sessions):
            goal = _request(client, 'POST', '/api/career-goals/', {
                'message': f'合成并发基准场次 {index + 1}（无真实个人材料）',
                'conditions': {'direction': 'Java后端'},
            })
            goal_ids.append(goal['id'])
            created = _request(client, 'POST', f"/api/career-goals/{goal['id']}/interviews", {
                'expected_version': goal['version'], 'role': 'java-backend', 'mode': 'interview',
                'max_questions': max_questions, 'duration_seconds': 3600,
            })
            session_ids.append(created['id'])
            session_enqueued_at[created['id']] = time.perf_counter()

        cold = []
        for session_id in session_ids:
            enqueued = session_enqueued_at[session_id]
            run_id = _latest_run(worker, session_id)
            if run_id is None:
                wave_failure = failure('cold_start', sessions, cold,
                                       ['initial_run_missing'],
                                       {'session_id': str(session_id)})
                break
            cold.append(run_id)
            enqueued_at[run_id] = enqueued
        if wave_failure is None:
            waves.append(('cold_start', cold))
            wave_failure = drain_wave('cold_start', cold)

        if wave_failure is None:
            for answer_index in range(1, max_questions + 1):
                name = f'warm_after_answer_{answer_index}'
                current_run_ids = []
                for goal_id, session_id in zip(goal_ids, session_ids):
                    session = _request(client, 'GET', f'/api/career-goals/{goal_id}/interviews/{session_id}')
                    if session['status'] != 'WAITING_FOR_USER':
                        wave_failure = failure(
                            name, sessions, current_run_ids,
                            [f"session_not_ready:{str(session['status']).lower()}"],
                            {'session_id': str(session_id), 'status': session['status']})
                        break
                    question = next(event for event in reversed(session['events'])
                                    if event['kind'] == 'question')
                    text = answers[(answer_index - 1) % len(answers)]
                    _request(client, 'POST',
                             f'/api/career-goals/{goal_id}/interviews/{session_id}/answers', {
                                 'expected_version': session['version'], 'question_id': question['id'],
                                 'text': text,
                             })
                    enqueued = time.perf_counter()
                    run_id = _latest_run(worker, session_id)
                    if run_id is None:
                        wave_failure = failure(
                            name, sessions, current_run_ids, ['answer_run_missing'],
                            {'session_id': str(session_id), 'question_id': str(question['id']),
                             'submitted_answers': answer_index})
                        break
                    current_run_ids.append(run_id)
                    enqueued_at[run_id] = enqueued
                if wave_failure is not None:
                    break
                waves.append((name, current_run_ids))
                wave_failure = drain_wave(name, current_run_ids)
                if wave_failure is not None:
                    break

        sessions_rows = _fetch(worker, 'SELECT id,status,question_count,stop_reason '
                                       'FROM app.career_interviews WHERE id=ANY(%s::uuid[]) '
                                       'ORDER BY created_at,id', (list(session_ids),))
        counts = _fetch(worker, "SELECT session_id,kind,count(*) AS n,"
                                "count(DISTINCT payload->>'text') AS distinct_text "
                                'FROM app.career_interview_events WHERE session_id=ANY(%s::uuid[]) '
                                'GROUP BY session_id,kind ORDER BY session_id,kind', (list(session_ids),))
        question_counts = {str(row['session_id']): int(row['n']) for row in counts if row['kind'] == 'question'}
        answer_counts = {str(row['session_id']): int(row['n']) for row in counts if row['kind'] == 'answer'}
        distinct_answers = {str(row['session_id']): int(row['distinct_text']) for row in counts if row['kind'] == 'answer'}
        expected_waves = ['cold_start'] + [f'warm_after_answer_{index}'
                                           for index in range(1, max_questions + 1)]
        checks = {
            'all_sessions_completed': all(row['status'] == 'COMPLETED' for row in sessions_rows),
            'all_runs_terminal_succeeded': all(row['status'] == 'SUCCEEDED' for row in all_runs),
            'run_count_matches_waves': len(all_runs) == sum(len(run_ids) for _, run_ids in waves),
            'all_waves_measured': len(measured_waves) == len(expected_waves),
            'wave_names_match_scenario': [wave['name'] for wave in measured_waves] == expected_waves,
            'all_waves_have_expected_runs': all(wave['expected_runs'] == sessions
                                                for wave in measured_waves),
            'wave_failure_is_none': wave_failure is None,
            'answer_count_matches_questions': all(answer_counts.get(str(row['id']), 0) == max_questions
                                                   for row in sessions_rows),
            'question_count_matches_answers': all(question_counts.get(str(row['id']), 0) == max_questions
                                                  for row in sessions_rows),
            'answer_texts_unique_per_session': all(distinct_answers.get(str(row['id']), 0) == max_questions
                                                   for row in sessions_rows),
            'scripted_origin_only': all(row['origin'] == 'scripted_protocol' for row in all_runs),
            'no_error_codes': all(row['error_code'] is None for row in all_runs),
            'all_waves_drained': all(wave['queue_pending_after'] == 0 and not wave['stalled']
                                     for wave in measured_waves),
        }
        return {
            'stream': stream,
            'user_id': user_id,
            'goal_ids': goal_ids,
            'session_ids': session_ids,
            'summary': {
                'sessions_expected': sessions,
                'sessions_completed': sum(1 for row in sessions_rows if row['status'] == 'COMPLETED'),
                'sessions_other': sum(1 for row in sessions_rows if row['status'] != 'COMPLETED'),
                'total_runs': len(all_runs),
                'total_wall_seconds': round(sum(wave['wall_seconds'] for wave in measured_waves), 6),
            },
            'waves': measured_waves,
            'wave_failure': wave_failure,
            'sessions': jsonable(sessions_rows),
            'checks': checks,
        }
    finally:
        if user_id is not None:
            asyncio.run(_delete_user(owner, user_id), loop_factory=asyncio.SelectorEventLoop)


def run_benchmark(api, worker, owner, *, sessions=DEFAULT_SESSIONS, arms=(1, 2),
                  max_questions=DEFAULT_MAX_QUESTIONS, out_dir=None):
    """Run identical synthetic arms that differ only in Worker count."""
    from fastapi.testclient import TestClient
    from interview_agent.api.app import create_app

    validate_services(api, worker, owner)
    if sessions < 1:
        raise ValueError('benchmark_sessions_must_be_positive')
    if not arms or any(item not in (1, 2, 4) for item in arms):
        raise ValueError('benchmark_workers_must_be_1_2_or_4')
    if max_questions not in (1, 2):
        raise ValueError('benchmark_max_questions_must_be_1_or_2')

    run_id = uuid4().hex
    out = Path(out_dir or Path('.private') / 'interview-runtime-benchmark') / run_id
    out.mkdir(parents=True, exist_ok=True)
    started_at = now_iso()
    arm_reports = []
    with TestClient(create_app(api), base_url=api.origin, raise_server_exceptions=False,
                    backend_options={'loop_factory': asyncio.SelectorEventLoop}) as client:
        client.headers['Origin'] = api.origin
        for workers in arms:
            arm = run_arm(api, worker, client, sessions=sessions, max_questions=max_questions,
                          answers=SYNTHETIC_ANSWERS, workers=workers, owner=owner)
            arm_reports.append({'workers': workers, **arm})
            (out / f'arm-{workers}.json').write_text(
                json.dumps(jsonable(arm), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    report = {
        'schema': REPORT_SCHEMA,
        'run_id': run_id,
        'started_at': started_at,
        'finished_at': now_iso(),
        'environment': {
            'python': sys.version,
            'platform': platform.platform(),
            'api_mode': api.mode,
            'worker_mode': worker.mode,
            'database': _database(api).dbname,
            'redis_db': worker.redis.db,
            'stream_pattern': STREAM_TEMPLATE,
        },
        'model': {'provider': 'scripted', 'origin': 'scripted_protocol', 'live_http_calls': 0},
        'scenario': {
            'sessions': sessions,
            'max_questions': max_questions,
            'answers': list(SYNTHETIC_ANSWERS),
            'waves': ['cold_start'] + [f'warm_after_answer_{index}' for index in range(1, max_questions + 1)],
        },
        'arms': arm_reports,
        'checks': {
            'same_scenario_all_arms': len({(arm['summary']['sessions_expected'], arm['summary']['total_runs'])
                                            for arm in arm_reports}) == 1,
            'all_arm_checks_passed': all(all(arm['checks'].values()) for arm in arm_reports),
        },
        'limitations': [
            'scripted provider only; no live model usage, latency or quality conclusion',
            'small synthetic sample; not a capacity or production SLO claim',
            'queue wait includes benchmark setup/dispatch time and uses one host clock',
            'receive polling and the one-second outbox cadence bound wall time; compare arms relatively',
            'run status/timestamps come from the test database; worker CPU/memory are not sampled',
            'a trusted runner must repeat both arms on the target ECS/Redis/PostgreSQL setup',
        ],
    }
    (out / 'report.json').write_text(json.dumps(jsonable(report), ensure_ascii=False, indent=2) + '\n',
                                     encoding='utf-8')
    (out / 'report.md').write_text(_markdown(report), encoding='utf-8')
    return {'report': report, 'output': str(out)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api-config', type=Path, required=True,
                        help='test API Settings JSON (PY_INTERVIEW_TEST_CONFIG)')
    parser.add_argument('--worker-config', type=Path, required=True,
                        help='test WorkerSettings JSON (PY_INTERVIEW_WORKER_TEST_CONFIG)')
    parser.add_argument('--owner-config', type=Path,
                        help='owner DatabaseSettings JSON; defaults to test-migration.json beside --api-config')
    parser.add_argument('--sessions', type=int, default=DEFAULT_SESSIONS)
    parser.add_argument('--workers', nargs='+', type=int, default=[1, 2],
                        help='arms to compare; only the Worker count changes')
    parser.add_argument('--max-questions', type=int, default=DEFAULT_MAX_QUESTIONS)
    parser.add_argument('--out', type=Path, default=Path('.private/interview-runtime-benchmark'))
    args = parser.parse_args(argv)

    from interview_agent.storage.config import DatabaseSettings, Settings
    from interview_agent.worker.config import WorkerSettings

    api = Settings.load(args.api_config)
    worker = WorkerSettings.load(args.worker_config)
    owner_path = args.owner_config or args.api_config.with_name('test-migration.json')
    owner = DatabaseSettings.model_validate_json(owner_path.read_text(encoding='utf-8'))
    result = run_benchmark(api, worker, owner, sessions=args.sessions, arms=tuple(args.workers),
                           max_questions=args.max_questions, out_dir=args.out)
    summary = {
        'run_id': result['report']['run_id'],
        'output': result['output'],
        'checks': result['report']['checks'],
        'arms': [{'workers': arm['workers'],
                  'waves': [{'name': wave['name'], 'completed': wave['completed_runs'],
                             'backlog': wave['backlog_runs'],
                             'queue_pending_after': wave['queue_pending_after'],
                             'redelivered': wave['redelivered_runs'],
                             'wall_seconds': wave['wall_seconds'],
                             'stalled': wave['stalled']} for wave in arm['waves']]}
                 for arm in result['report']['arms']],
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if result['report']['checks']['all_arm_checks_passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
