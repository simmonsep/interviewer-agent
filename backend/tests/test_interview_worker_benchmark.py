"""Checks for the runtime benchmark's aggregation and its opt-in two-arm run."""
import os

import pytest

from interview_agent.evaluation import interview_worker_benchmark as benchmark
from interview_agent.evaluation.interview_worker_benchmark import (
    aggregate_runs, percentile, stream_for, summarize_wave,
)
from interview_agent.worker.config import WorkerSettings
from test_postgres import pg_settings  # noqa: F401 - pytest fixture used by the opt-in test


def test_stream_name_is_independent_and_inside_the_queue_allow_list():
    nonce = 'a' * 32
    assert stream_for(nonce) == 'py-interview:test:%s:jobs:v1:interviews' % nonce
    with pytest.raises(ValueError, match='benchmark_nonce_must_be_32_hex_characters'):
        stream_for('short')
    with pytest.raises(ValueError):
        stream_for('g' * 32)


@pytest.fixture(scope='session')
def worker_settings(pg_settings):
    path = os.environ.get('PY_INTERVIEW_WORKER_TEST_CONFIG')
    if not path:
        pytest.skip('Set PY_INTERVIEW_WORKER_TEST_CONFIG to the new private test-worker.json')
    settings = WorkerSettings.load(path)
    assert settings.mode == 'test' and settings.redis.db == 1
    assert settings.database.dbname == 'py_interview_test'
    return settings


def test_percentile_and_wave_summary_keep_denominator_and_failures_visible():
    assert percentile([], 0.5) is None
    assert percentile([10, 20], 0.5) == 15
    runs = [
        {'status': 'SUCCEEDED', 'queue_wait_ms': 2, 'execution_ms': 3, 'end_to_end_ms': 5,
         'dispatch_count': 1, 'attempt': 1},
        {'status': 'SUCCEEDED', 'queue_wait_ms': 4, 'execution_ms': 6, 'end_to_end_ms': 10,
         'dispatch_count': 2, 'attempt': 1},
        {'status': 'FAILED', 'queue_wait_ms': None, 'execution_ms': None, 'end_to_end_ms': None,
         'dispatch_count': 1, 'attempt': 2},
    ]
    summary = summarize_wave('cold_start', runs, wall_seconds=2, workers=2, stalled=False,
                             backlog_runs=3, queue_pending_after=0, stream_length_after=3)
    assert summary['expected_runs'] == 3
    assert summary['backlog_runs'] == 3
    assert summary['completed_runs'] == 2
    assert summary['failed_runs'] == 1
    assert summary['status_counts'] == {'FAILED': 1, 'SUCCEEDED': 2}
    assert summary['throughput_runs_per_second'] == 1
    assert summary['queue_wait_ms']['p50'] == 3
    assert summary['execution_ms']['max'] == 6
    assert summary['redelivered_runs'] == 1
    assert summary['max_attempt'] == 2
    assert summary['queue_pending_after'] == 0


def test_aggregate_reports_zero_completion_without_hiding_an_error():
    summary = aggregate_runs([{'status': 'FAILED'}], wall_seconds=0.5, workers=1)
    assert summary['completed_runs'] == 0
    assert summary['throughput_runs_per_second'] == 0
    assert summary['status_counts'] == {'FAILED': 1}


class _SequenceDouble:
    """In-memory API/Worker double.

    A session only becomes ``WAITING_FOR_USER`` after the Worker drains the run
    that created the question.  This makes read-before-drain visible instead of
    hiding it behind PG/Redis state.
    """

    def __init__(self, *, max_questions, stall_drain=None, missing_run_on_answer=None):
        self.max_questions = max_questions
        self.stall_drain = stall_drain
        self.missing_run_on_answer = missing_run_on_answer
        self.events = []
        self.status = {}
        self.version = {}
        self.answered = {}
        self.questions_seen = {}
        self.events_by_session = {}
        self.session_runs = {}
        self.runs = {}
        self.run_index = 0
        self.session_index = 0
        self.goal_index = 0
        self.drain_count = 0
        self.answer_submissions = 0
        self.get_calls = 0
        self.missing_run_sessions = set()

    def _new_run(self, session_id, kind):
        self.run_index += 1
        run_id = f'run-{self.run_index:02d}'
        self.runs[run_id] = {'session_id': session_id, 'kind': kind, 'status': 'PENDING'}
        self.session_runs.setdefault(session_id, []).append(run_id)
        return run_id

    def _add_question(self, session_id):
        self.questions_seen[session_id] += 1
        self.events_by_session[session_id].append({
            'kind': 'question',
            'id': f"q-{session_id}-{self.questions_seen[session_id]}",
        })

    def request(self, client, method, path, body=None):
        parts = [part for part in path.split('/') if part]
        if method == 'POST' and path == '/api/auth/sign-up/email':
            return {'user': {'id': 'user-1'}}
        if method == 'POST' and parts == ['api', 'career-goals']:
            self.goal_index += 1
            goal_id = f'goal-{self.goal_index}'
            self.events.append(('create_goal', goal_id))
            return {'id': goal_id, 'version': 1}
        if method == 'POST' and len(parts) == 4 and parts[3] == 'interviews':
            self.session_index += 1
            session_id = f'session-{self.session_index}'
            self.status[session_id] = 'PENDING'
            self.version[session_id] = 1
            self.answered[session_id] = 0
            self.questions_seen[session_id] = 0
            self.events_by_session[session_id] = []
            self._new_run(session_id, 'cold_start')
            self.events.append(('create_session', session_id))
            return {'id': session_id}
        if method == 'GET' and len(parts) == 5 and parts[3] == 'interviews':
            session_id = parts[4]
            self.get_calls += 1
            self.events.append(('get', session_id))
            return {
                'id': session_id,
                'status': self.status[session_id],
                'version': self.version[session_id],
                'events': list(self.events_by_session[session_id]),
            }
        if method == 'POST' and len(parts) == 6 and parts[3] == 'interviews' and parts[5] == 'answers':
            session_id = parts[4]
            if self.status[session_id] != 'WAITING_FOR_USER':
                raise AssertionError(f'answer submitted before session ready: {session_id}')
            self.answer_submissions += 1
            self.events.append(('post_answer', session_id))
            self.answered[session_id] += 1
            self.status[session_id] = 'PENDING'
            self.version[session_id] += 1
            if self.answer_submissions == self.missing_run_on_answer:
                self.missing_run_sessions.add(session_id)
            else:
                self._new_run(session_id, 'answer')
            return {'ok': True}
        raise AssertionError(f'unexpected request: {method} {path}')

    def latest_run(self, worker, session_id):
        if session_id in self.missing_run_sessions:
            self.missing_run_sessions.remove(session_id)
            return None
        runs = self.session_runs.get(session_id) or []
        return runs[-1] if runs else None

    async def drain(self, worker, goal_ids, stream, run_ids, workers, timings):
        self.drain_count += 1
        self.events.append(('drain', tuple(run_ids)))
        if self.stall_drain == self.drain_count:
            return {
                'wall_seconds': 0.01,
                'errors': [{'stage': 'worker', 'error': 'SyntheticStall', 'message': 'wave stalled'}],
                'stalled': True,
                'backlog_runs': len(run_ids),
                'queue_pending_after': len(run_ids),
                'stream_length_after': len(run_ids),
            }
        for run_id in run_ids:
            run = self.runs[run_id]
            run['status'] = 'SUCCEEDED'
            session_id = run['session_id']
            self.version[session_id] += 1
            if run['kind'] == 'cold_start':
                self.status[session_id] = 'WAITING_FOR_USER'
                self._add_question(session_id)
            elif self.answered[session_id] >= self.max_questions:
                self.status[session_id] = 'COMPLETED'
            else:
                self.status[session_id] = 'WAITING_FOR_USER'
                self._add_question(session_id)
        return {
            'wall_seconds': 0.01,
            'errors': [],
            'stalled': False,
            'backlog_runs': len(run_ids),
            'queue_pending_after': 0,
            'stream_length_after': 0,
        }

    def runs_for_wave(self, worker, run_ids, wave, timings, enqueued_at):
        rows = []
        for run_id in run_ids:
            run = self.runs[run_id]
            rows.append({
                'run_id': run_id,
                'session_id': run['session_id'],
                'wave': wave,
                'status': run['status'] if run['status'] != 'PENDING' else 'FAILED',
                'error_code': None,
                'attempt': 1,
                'fencing_token': 1,
                'dispatch_count': 1,
                'origin': 'scripted_protocol',
                'model_requests': 1,
                'queue_wait_ms': 1.0,
                'claim_ms': 0.5,
                'execution_ms': 0.5,
                'commit_ms': 0.1,
                'end_to_end_ms': 1.1,
            })
        return rows

    def fetch(self, settings, statement, params=()):
        session_ids = list(params[0]) if params else list(self.status)
        if 'app.career_interviews' in statement:
            return [{
                'id': session_id,
                'status': self.status[session_id],
                'question_count': self.questions_seen[session_id],
                'stop_reason': None,
            } for session_id in session_ids]
        rows = []
        for session_id in session_ids:
            questions = self.questions_seen.get(session_id, 0)
            answers = self.answered.get(session_id, 0)
            if questions:
                rows.append({'session_id': session_id, 'kind': 'question',
                             'n': questions, 'distinct_text': questions})
            if answers:
                rows.append({'session_id': session_id, 'kind': 'answer',
                             'n': answers, 'distinct_text': answers})
        return rows

    async def delete_user(self, owner, user_id):
        return None


def _run_sequence(monkeypatch, double):
    monkeypatch.setattr(benchmark, '_request', double.request)
    monkeypatch.setattr(benchmark, '_latest_run', double.latest_run)
    monkeypatch.setattr(benchmark, '_drain', double.drain)
    monkeypatch.setattr(benchmark, '_runs_for_wave', double.runs_for_wave)
    monkeypatch.setattr(benchmark, '_fetch', double.fetch)
    monkeypatch.setattr(benchmark, '_delete_user', double.delete_user)
    return benchmark.run_arm(
        object(), object(), object(), sessions=2, max_questions=double.max_questions,
        answers=('合成回答一', '合成回答二'), workers=1, owner=object(),
    )


@pytest.mark.parametrize('max_questions', [1, 2])
def test_run_arm_drains_cold_start_before_reading_and_answers_after_drain(
        monkeypatch, max_questions):
    double = _SequenceDouble(max_questions=max_questions)
    report = _run_sequence(monkeypatch, double)

    expected_waves = ['cold_start'] + [f'warm_after_answer_{index}'
                                       for index in range(1, max_questions + 1)]
    assert [wave['name'] for wave in report['waves']] == expected_waves
    assert all(wave['backlog_runs'] == 2 for wave in report['waves'])
    assert all(wave['expected_runs'] == 2 for wave in report['waves'])
    assert all(wave['completed_runs'] == 2 for wave in report['waves'])
    assert all(wave['stalled'] is False for wave in report['waves'])
    assert all(wave['queue_pending_after'] == 0 for wave in report['waves'])
    assert report['summary']['sessions_completed'] == 2
    assert report['summary']['total_runs'] == 2 * (max_questions + 1)
    assert report['wave_failure'] is None
    assert all(report['checks'].values())

    sequence = [event for event in double.events
                if event[0] in {'drain', 'get', 'post_answer'}]
    assert [event[0] for event in sequence] == (
        ['drain'] + ['get', 'post_answer', 'get', 'post_answer', 'drain'] * max_questions
    )
    assert [len(event[1]) for event in sequence if event[0] == 'drain'] == [2] * (max_questions + 1)


def test_run_arm_reports_stalled_wave_without_reading_a_pending_session(monkeypatch):
    double = _SequenceDouble(max_questions=2, stall_drain=1)
    report = _run_sequence(monkeypatch, double)

    assert [wave['name'] for wave in report['waves']] == ['cold_start']
    assert report['wave_failure']['wave'] == 'cold_start'
    assert report['wave_failure']['expected_runs'] == 2
    assert report['wave_failure']['actual_runs'] == 2
    assert 'stalled' in report['wave_failure']['reasons']
    assert report['checks']['wave_failure_is_none'] is False
    assert report['checks']['all_waves_measured'] is False
    assert report['summary']['sessions_completed'] == 0
    assert double.get_calls == 0
    assert double.answer_submissions == 0
    assert [event[0] for event in double.events if event[0] in {'get', 'post_answer'}] == []


def test_run_arm_reports_missing_answer_run_without_submitting_the_next_answer(monkeypatch):
    double = _SequenceDouble(max_questions=2, missing_run_on_answer=1)
    report = _run_sequence(monkeypatch, double)

    assert [wave['name'] for wave in report['waves']] == ['cold_start']
    assert report['wave_failure']['wave'] == 'warm_after_answer_1'
    assert report['wave_failure']['expected_runs'] == 2
    assert report['wave_failure']['actual_runs'] == 0
    assert 'answer_run_missing' in report['wave_failure']['reasons']
    assert report['wave_failure']['evidence']['submitted_answers'] == 1
    assert report['checks']['wave_failure_is_none'] is False
    assert double.answer_submissions == 1
    assert double.get_calls == 1


def _service(mode='test', dbname='py_interview_test', redis_db=1):
    from types import SimpleNamespace

    database = SimpleNamespace(host='127.0.0.1', port=5432, dbname=dbname)
    return SimpleNamespace(mode=mode, database=database, redis=SimpleNamespace(db=redis_db))


def test_validate_services_refuses_non_test_database_before_creating_rows():
    from interview_agent.evaluation.interview_worker_benchmark import validate_services

    validate_services(_service(), _service(), _service().database)
    with pytest.raises(ValueError, match='benchmark_requires_test_mode'):
        validate_services(_service(mode='development'), _service(), _service().database)
    with pytest.raises(ValueError, match='benchmark_requires_py_interview_test'):
        validate_services(_service(dbname='py_interview'), _service(), _service().database)
    with pytest.raises(ValueError, match='benchmark_requires_test_redis_db_1'):
        validate_services(_service(), _service(redis_db=0), _service().database)
    with pytest.raises(ValueError, match='benchmark_owner_database_mismatch'):
        validate_services(_service(), _service(), _service(dbname='py_interview').database)


@pytest.mark.postgres
@pytest.mark.redis
@pytest.mark.skipif(not os.environ.get('PY_INTERVIEW_RUNTIME_BENCHMARK'),
                    reason='opt-in: real test PG/Redis and scripted Worker runs')
def test_one_and_two_workers_finish_the_same_synthetic_scenario(pg_settings, worker_settings, tmp_path):
    from interview_agent.evaluation.interview_worker_benchmark import run_benchmark

    result = run_benchmark(pg_settings[0], worker_settings, pg_settings[1], sessions=2, arms=(1, 2),
                           max_questions=2, out_dir=tmp_path)
    report = result['report']
    assert report['checks']['all_arm_checks_passed'] is True
    assert [arm['workers'] for arm in report['arms']] == [1, 2]
    for arm in report['arms']:
        assert [wave['name'] for wave in arm['waves']] == [
            'cold_start', 'warm_after_answer_1', 'warm_after_answer_2']
        for wave in arm['waves']:
            assert wave['backlog_runs'] == 2
            assert wave['completed_runs'] == 2
            assert wave['queue_pending_after'] == 0
            assert wave['stalled'] is False
