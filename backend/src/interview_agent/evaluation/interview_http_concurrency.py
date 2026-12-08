"""Bounded HTTP concurrency probe for the isolated scripted interview API.

This is the trusted-side companion to ``interview_worker_benchmark``.  It uses
the product HTTP API a browser uses, creates synthetic accounts/goals/sessions,
prepares four independent sessions to their first answerable question, and
releases their answer submissions at one departure point.  Each session is then
polled through the existing read endpoint until the next question or the
expected terminal state.

The probe never calls a model, never reads product credentials and refuses a
non-loopback target.  Before the first write it also needs a service bound by
this process: the trusted entry loads and validates the test API/Worker/owner
configs, starts a dedicated Uvicorn API and scripted Worker, keeps them alive
for the duration of the probe, and hands the actual ephemeral loopback address
to the HTTP client.  A config proof file is only a preflight record; it cannot
authorise an already-running service, because a different service on the same
port must never receive writes.

Trusted entry (API and Worker are started and stopped by this command)::

    python -m interview_agent.evaluation.interview_http_concurrency run \
        --api-config /path/test.json --worker-config /path/test-worker.json \
        --owner-config /path/test-migration.json --sessions 4 --max-questions 1

Optional config preflight only (does not probe and cannot authorise a target)::

    python -m interview_agent.evaluation.interview_http_concurrency launch-proof \
        --api-config /path/test.json --worker-config /path/test-worker.json \
        --owner-config /path/test-migration.json --proof-out /path/preflight.json

Offline regression injects an app/worker factory instead; those reports are
marked ``simulated`` and their model-call count stays unknown.  Logs and
reports keep synthetic IDs and aggregate timings only.  The report is evidence
for a later trusted run; small samples are not a capacity promise.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

REPORT_SCHEMA = 'interview-http-concurrency-v1'
LAUNCH_PROOF_SCHEMA = 'interview-http-concurrency-launch-v1'
LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1'}
DEFAULT_SESSIONS = 4
DEFAULT_ROUNDS = 1
DEFAULT_MAX_QUESTIONS = 1
DEFAULT_REQUEST_TIMEOUT = 5.0
DEFAULT_MAX_POLLS = 300
DEFAULT_POLL_INTERVAL = 0.1
MAX_SESSIONS = 32
TERMINAL_STATUSES = {'COMPLETED', 'FAILED', 'CANCELLED', 'STALE', 'WAITING_CREDENTIALS'}


class ProbeError(RuntimeError):
    """A failure that must appear in the report instead of escaping the probe."""

    def __init__(self, failure_code, **evidence):
        super().__init__(failure_code)
        self.code = failure_code
        self.evidence = evidence

    def as_dict(self):
        return {'code': self.code, 'evidence': self.evidence}


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def expected_runtime():
    """The mode the probe is allowed to write to; not proof that it is running."""
    return {
        'mode': 'test',
        'database': 'py_interview_test',
        'redis_db': 1,
        'assessment_mode': 'scripted',
        'provider': 'scripted',
        'transport': 'http',
    }


def validate_target(base_url):
    """Refuse anything but an explicit, credential-free loopback test target."""
    parsed = urlsplit(base_url)
    if parsed.scheme != 'http':
        raise ValueError('http_concurrency_requires_http')
    if parsed.username or parsed.password:
        raise ValueError('http_concurrency_forbids_embedded_credentials')
    host = (parsed.hostname or '').lower()
    if not host:
        raise ValueError('http_concurrency_requires_host')
    if host not in LOOPBACK_HOSTS:
        raise ValueError('http_concurrency_requires_loopback')
    return parsed


def _normalized_base_url(base_url):
    return str(base_url).rstrip('/')


def validate_test_configs(base_url, api_config, worker_config, owner_config=None):
    """Re-read the trusted configs and return the runtime they actually describe.

    Reuses the Worker benchmark's isolated-pair validation (test mode, test
    database, same host/port, Redis DB 1, owner database) and adds the scripted
    interview criteria plus the exact loopback origin.  Only non-secret fields
    are returned so a proof file never records passwords or connection strings.
    """
    from interview_agent.storage.config import DatabaseSettings, Settings
    from interview_agent.worker.config import WorkerSettings

    from .interview_worker_benchmark import validate_services

    base_url = _normalized_base_url(base_url)
    parsed = validate_target(base_url)
    api = Settings.load(api_config)
    worker = WorkerSettings.load(worker_config)
    owner_path = (Path(owner_config) if owner_config
                  else Path(api_config).with_name('test-migration.json'))
    owner = DatabaseSettings.model_validate_json(owner_path.read_text(encoding='utf-8'))
    validate_services(api, worker, owner)
    if api.assessment_mode != 'scripted' or worker.assessment_mode != 'scripted':
        raise ValueError('http_concurrency_requires_scripted_assessment')
    if api.origin != base_url:
        raise ValueError('http_concurrency_target_config_mismatch')
    if (parsed.hostname or '').lower() not in LOOPBACK_HOSTS:
        raise ValueError('http_concurrency_requires_loopback')
    return {
        'mode': api.mode,
        'database': api.database.dbname,
        'redis_db': worker.redis.db,
        'assessment_mode': api.assessment_mode,
        'provider': 'scripted',
        'transport': 'http',
        'origin': api.origin,
    }


def build_launch_proof(base_url, api_config, worker_config, owner_config=None, *,
                       run_id=None):
    """Build a config preflight record; it does not authorise a running service."""
    verified = validate_test_configs(base_url, api_config, worker_config, owner_config)
    return {
        'schema': LAUNCH_PROOF_SCHEMA,
        'run_id': run_id or uuid4().hex,
        'created_at': now_iso(),
        'base_url': _normalized_base_url(base_url),
        'api_config_path': str(Path(api_config).resolve()),
        'worker_config_path': str(Path(worker_config).resolve()),
        'owner_config_path': str(Path(
            owner_config if owner_config else Path(api_config).with_name('test-migration.json')
        ).resolve()),
        'verified_runtime': verified,
    }


def write_launch_proof(path, proof):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(proof, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return path


def verify_launch_proof(path, base_url):
    """Re-validate a config preflight record; never grants access to a target."""
    if path is None:
        raise ProbeError('launch_proof_missing',
                         reason='a config preflight record was not provided')
    try:
        proof = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise ProbeError('launch_proof_unreadable', path=str(path),
                         error=type(error).__name__) from None
    if not isinstance(proof, dict) or proof.get('schema') != LAUNCH_PROOF_SCHEMA:
        raise ProbeError('launch_proof_schema_mismatch', path=str(path))
    if not proof.get('run_id'):
        raise ProbeError('launch_proof_missing_run_id', path=str(path))
    if _normalized_base_url(base_url) != proof.get('base_url'):
        raise ProbeError('launch_proof_target_mismatch', proof_base_url=proof.get('base_url'),
                         target=_normalized_base_url(base_url))
    try:
        verified = validate_test_configs(
            proof['base_url'], proof['api_config_path'], proof['worker_config_path'],
            proof.get('owner_config_path'))
    except (KeyError, OSError, ValueError) as error:
        raise ProbeError('launch_proof_invalid', path=str(path),
                         reason=str(error)[:200]) from None
    if verified != proof.get('verified_runtime'):
        raise ProbeError('launch_proof_runtime_mismatch', path=str(path))
    return {
        'proof_path': str(Path(path).resolve()),
        'run_id': proof['run_id'],
        'created_at': proof.get('created_at'),
        'verified_runtime': verified,
    }


class _LoopbackUvicorn:
    """A Uvicorn API bound to a fresh loopback socket for this run only."""

    def __init__(self, app):
        self.app = app
        self.socket = None
        self.server = None
        self.thread = None
        self.port = None
        self.base_url = None

    def start(self, timeout):
        import uvicorn

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('127.0.0.1', 0))
            sock.listen(2048)
        except OSError as error:
            sock.close()
            raise ProbeError('service_start_failed', reason='loopback_bind_failed',
                             error=type(error).__name__) from None
        self.socket = sock
        self.port = sock.getsockname()[1]
        self.base_url = f'http://127.0.0.1:{self.port}'
        config = uvicorn.Config(self.app, host='127.0.0.1', port=self.port,
                                log_level='warning', access_log=False)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(
            target=self.server.run, kwargs={'sockets': [sock]}, daemon=True,
            name='interview-http-concurrency-api')
        self.thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.server.started:
                return
            if not self.thread.is_alive():
                raise ProbeError('service_start_failed', reason='api_thread_exited',
                                 port=self.port)
            time.sleep(0.02)
        raise ProbeError('service_start_failed', reason='api_startup_timeout',
                         port=self.port)

    def alive(self):
        return (self.thread is not None and self.thread.is_alive()
                and bool(self.server and self.server.started))

    def stop(self):
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(timeout=5)
        if self.socket is not None:
            try:
                self.socket.close()
            except OSError:
                pass


class _SubprocessWorker:
    def __init__(self, process, log):
        self.process = process
        self.log = log

    def alive(self):
        return self.process.poll() is None

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.log.close()

    def evidence(self):
        return {'kind': 'subprocess', 'pid': self.process.pid,
                'returncode': self.process.poll()}


class BoundService:
    """API and Worker started by this process; the only address the probe may use."""

    def __init__(self, *, base_url, origin, verified, api_config_path,
                 worker_config_path, owner_config_path, server, worker,
                 simulated, worker_kind):
        self.base_url = _normalized_base_url(base_url)
        self.origin = origin
        self.verified = verified
        self.api_config_path = str(api_config_path)
        self.worker_config_path = str(worker_config_path)
        self.owner_config_path = str(owner_config_path)
        self.server = server
        self.worker = worker
        self.simulated = simulated
        self.worker_kind = worker_kind

    @property
    def port(self):
        return urlsplit(self.base_url).port

    def instance(self):
        return {
            'base_url': self.base_url,
            'port': self.port,
            'api': 'uvicorn',
            'worker': self.worker_kind,
        }

    def alive(self):
        api_alive = self.server.alive() if hasattr(self.server, 'alive') else True
        worker_alive = (self.worker.alive() if hasattr(self.worker, 'alive') else True)
        return api_alive and worker_alive

    def exit_evidence(self):
        evidence = {'api_alive': self.server.alive() if hasattr(self.server, 'alive') else True}
        if hasattr(self.worker, 'evidence'):
            evidence['worker'] = self.worker.evidence()
        return evidence

    def stop(self):
        if hasattr(self.worker, 'stop'):
            self.worker.stop()
        self.server.stop()


def _start_scripted_worker(worker_config, *, log_path, startup_timeout):
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = log_path.open('ab')
    source = str(Path(__file__).resolve().parents[2])
    environment = os.environ.copy()
    environment['PYTHONPATH'] = (source + os.pathsep + environment['PYTHONPATH']
                                 if environment.get('PYTHONPATH') else source)
    command = [sys.executable, '-m', 'interview_agent.interviews.worker',
               '--config', str(Path(worker_config).resolve()), '--provider', 'scripted']
    try:
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                   env=environment)
    except OSError as error:
        log.close()
        raise ProbeError('service_start_failed', reason='worker_spawn_failed',
                         error=type(error).__name__) from None
    deadline = time.monotonic() + min(1.0, startup_timeout)
    while time.monotonic() < deadline:
        if process.poll() is not None:
            log.close()
            raise ProbeError('service_start_failed', reason='worker_exited',
                             exit_code=process.returncode)
        time.sleep(0.05)
    return _SubprocessWorker(process, log)


def start_test_service(*, api_config, worker_config, owner_config=None,
                       app_factory=None, worker_factory=None,
                       startup_timeout=10.0, worker_log=None):
    """Load validated configs, start a private loopback API/Worker, and hold them."""
    from interview_agent.api.app import create_app
    from interview_agent.storage.config import Settings

    try:
        api = Settings.load(api_config)
        verified = validate_test_configs(
            api.origin, api_config, worker_config, owner_config)
    except (OSError, ValueError) as error:
        raise ProbeError('service_config_invalid', reason=str(error)[:200]) from None

    simulated = app_factory is not None or worker_factory is not None
    try:
        app = app_factory(api) if app_factory is not None else create_app(api)
    except Exception as error:  # noqa: BLE001 - startup evidence
        raise ProbeError('service_start_failed', reason='app_factory_failed',
                         error=type(error).__name__, message=str(error)[:200],
                         verified=verified) from None

    server = _LoopbackUvicorn(app)
    try:
        server.start(startup_timeout)
    except ProbeError as error:
        server.stop()
        error.evidence.setdefault('verified', verified)
        raise

    worker = None
    try:
        if worker_factory is not None:
            worker = worker_factory()
            worker_kind = 'injected'
        else:
            worker_kind = 'scripted_subprocess'
            worker = _start_scripted_worker(
                worker_config,
                log_path=worker_log or Path('.private') / 'interview-http-concurrency-worker.log',
                startup_timeout=startup_timeout)
    except ProbeError as error:
        server.stop()
        error.evidence.setdefault('verified', verified)
        raise
    except Exception as error:  # noqa: BLE001 - startup evidence
        server.stop()
        raise ProbeError('service_start_failed', reason='worker_factory_failed',
                         error=type(error).__name__, message=str(error)[:200],
                         verified=verified) from None

    return BoundService(
        base_url=server.base_url, origin=api.origin, verified=verified,
        api_config_path=Path(api_config).resolve(),
        worker_config_path=Path(worker_config).resolve(),
        owner_config_path=Path(
            owner_config if owner_config else Path(api_config).with_name('test-migration.json')
        ).resolve(),
        server=server, worker=worker, simulated=simulated, worker_kind=worker_kind)


def validate_scenario(*, sessions, rounds, max_questions, max_polls, poll_interval,
                      request_timeout):
    if not 1 <= sessions <= MAX_SESSIONS:
        raise ValueError(f'http_concurrency_sessions_must_be_1_to_{MAX_SESSIONS}')
    if not 1 <= max_questions:
        raise ValueError('http_concurrency_max_questions_must_be_positive')
    if not 1 <= rounds <= max_questions:
        raise ValueError('http_concurrency_rounds_must_be_1_to_max_questions')
    if not 1 <= max_polls <= 1000:
        raise ValueError('http_concurrency_max_polls_must_be_1_to_1000')
    if poll_interval < 0:
        raise ValueError('http_concurrency_poll_interval_must_be_non_negative')
    if request_timeout <= 0:
        raise ValueError('http_concurrency_request_timeout_must_be_positive')


def answer_marker(nonce, index, round_index):
    """Unique synthetic marker for one session in one round; no user data."""
    return f'合成并发-{nonce[:8]}-s{index + 1:02d}-r{round_index}'


def _events(body):
    return list(body.get('events') or []) if isinstance(body, dict) else []


def _questions(body):
    return [event for event in _events(body) if event.get('kind') == 'question']


def _answers(body):
    return [event for event in _events(body) if event.get('kind') == 'answer']


def _latest_question(body):
    questions = _questions(body)
    return questions[-1] if questions else None


async def _call(client, method, path, *, body=None, key=None, timeout=None):
    """One HTTP call with an explicit outcome; never hides timeout/environment errors."""
    headers = {'Idempotency-Key': key} if key else {}
    options = {} if timeout is None else {'timeout': timeout}
    started = time.perf_counter()
    try:
        response = await client.request(method, path, json=body, headers=headers, **options)
    except httpx.TimeoutException as error:
        return {'started_at': started, 'finished_at': time.perf_counter(),
                'status_code': None, 'code': None, 'body': None,
                'outcome': 'timeout', 'error': type(error).__name__}
    except httpx.HTTPError as error:
        return {'started_at': started, 'finished_at': time.perf_counter(),
                'status_code': None, 'code': None, 'body': None,
                'outcome': 'environment_failure', 'error': type(error).__name__}
    parsed = None
    try:
        parsed = response.json()
    except ValueError:
        parsed = None
    code = parsed.get('code') if isinstance(parsed, dict) else None
    if response.status_code >= 500:
        outcome = 'environment_failure'
    elif response.status_code == 409:
        outcome = 'conflict'
    elif response.status_code < 300:
        outcome = 'accepted'
    else:
        outcome = 'rejected'
    return {'started_at': started, 'finished_at': time.perf_counter(),
            'status_code': response.status_code, 'code': code, 'body': parsed,
            'outcome': outcome, 'error': None}


def _accepted(result):
    return result['outcome'] == 'accepted' and isinstance(result['body'], dict)


async def _wait_for(client, path, predicate, *, max_polls, poll_interval, timeout):
    """Bounded read-side polling; returns the last observation, never sleeps unbounded."""
    observation = None
    for _ in range(max_polls):
        observation = await _call(client, 'GET', path, timeout=timeout)
        if observation['outcome'] in ('timeout', 'environment_failure'):
            return observation
        if isinstance(observation['body'], dict) and predicate(observation['body']):
            return observation
        await asyncio.sleep(poll_interval)
    return observation


async def _prepare_sessions(client, *, nonce, sessions, max_questions, timeout,
                            max_polls, poll_interval, signup=True):
    user_id = None
    if signup:
        created_user = await _call(client, 'POST', '/api/auth/sign-up/email', body={
            'name': 'Synthetic HTTP concurrency probe',
            'email': f'http-concurrency-{nonce}@example.com',
            'password': 'Synthetic-concurrency-password-42!',
        }, key=uuid4().hex, timeout=timeout)
        if not _accepted(created_user):
            raise ProbeError('signup_failed', outcome=created_user['outcome'],
                             status_code=created_user['status_code'], code=created_user['code'])
        user_id = (created_user['body'].get('user') or {}).get('id')
        if not user_id:
            raise ProbeError('signup_missing_user_id', status_code=created_user['status_code'])

    prepared = []
    for index in range(sessions):
        goal = await _call(client, 'POST', '/api/career-goals/', body={
            'message': f'合成 HTTP 并发场次 {index + 1}（无真实个人材料）',
            'conditions': {'direction': 'Java后端'},
        }, key=uuid4().hex, timeout=timeout)
        if not _accepted(goal) or not goal['body'].get('id'):
            raise ProbeError('goal_create_failed', index=index + 1,
                             outcome=goal['outcome'], status_code=goal['status_code'],
                             code=goal['code'])
        goal_id = goal['body']['id']
        created = await _call(client, 'POST', f'/api/career-goals/{goal_id}/interviews', body={
            'expected_version': goal['body'].get('version'),
            'role': 'java-backend', 'mode': 'interview',
            'max_questions': max_questions, 'duration_seconds': 3600,
        }, key=uuid4().hex, timeout=timeout)
        if not _accepted(created) or not created['body'].get('id'):
            raise ProbeError('session_create_failed', index=index + 1, goal_id=goal_id,
                             outcome=created['outcome'], status_code=created['status_code'],
                             code=created['code'])
        session_id = created['body']['id']
        path = f'/api/career-goals/{goal_id}/interviews/{session_id}'
        ready = await _wait_for(
            client, path,
            lambda body: (body.get('status') == 'WAITING_FOR_USER'
                          and _latest_question(body) is not None),
            max_polls=max_polls, poll_interval=poll_interval, timeout=timeout)
        body = ready['body'] if ready else None
        question = _latest_question(body) if isinstance(body, dict) else None
        if (not isinstance(body, dict) or body.get('status') != 'WAITING_FOR_USER'
                or question is None):
            raise ProbeError(
                'session_not_ready', index=index + 1, session_id=session_id,
                status=(body or {}).get('status') if isinstance(body, dict) else None,
                outcome=(ready or {}).get('outcome'),
                status_code=(ready or {}).get('status_code'),
                code=(ready or {}).get('code'))
        prepared.append({
            'index': index + 1,
            'goal_id': goal_id,
            'session_id': session_id,
            'path': path,
            'question_id': question['id'],
            'version': body.get('version'),
            'question_events_before': len(_questions(body)),
        })
    return prepared, user_id


def _reconcile(item, marker, submit, final, *, round_index, max_questions):
    body = final['body'] if isinstance(final, dict) and isinstance(final['body'], dict) else {}
    answers = [event for event in _answers(body)
               if (event.get('payload') or {}).get('text') == marker]
    questions = _questions(body)
    new_questions = questions[item['question_events_before']:]
    answer_count = len(answers)
    answer_text_matches = answer_count == 1
    question_matches = bool(answers) and all(
        (event.get('payload') or {}).get('question_id') == item['question_id']
        for event in answers)
    expected_terminal = 'COMPLETED' if round_index >= max_questions else 'WAITING_FOR_USER'
    status = body.get('status')
    terminal_matches = status == expected_terminal
    if expected_terminal == 'WAITING_FOR_USER':
        terminal_matches = terminal_matches and bool(new_questions)
    else:
        terminal_matches = terminal_matches and not new_questions
    accepted_ms = (submit['finished_at'] - submit['started_at']) * 1000
    business_ms = (final['finished_at'] - submit['finished_at']) * 1000
    departure = submit.get('departure_at', submit['started_at'])
    total_ms = (final['finished_at'] - departure) * 1000
    passed = (submit['outcome'] == 'accepted' and answer_text_matches and question_matches
              and terminal_matches)
    return {
        'index': item['index'],
        'goal_id': item['goal_id'],
        'session_id': item['session_id'],
        'question_id': item['question_id'],
        'marker': marker,
        'submit_status': submit['status_code'],
        'submit_code': submit['code'],
        'submit_outcome': submit['outcome'],
        'submit_started_ms': round((submit['started_at'] - departure) * 1000, 6),
        'accept_latency_ms': round(accepted_ms, 6),
        'business_status': status,
        'business_completed_ms': round(business_ms, 6),
        'total_to_observation_ms': round(total_ms, 6),
        'next_question_id': new_questions[-1]['id'] if new_questions else None,
        'answer_count': answer_count,
        'question_count': len(questions),
        'session_version': body.get('version'),
        'answer_text_matches': answer_text_matches,
        'question_matches': question_matches,
        'terminal_matches': terminal_matches,
        'expected_terminal': expected_terminal,
        'passed': passed,
    }


async def _submit_round(client, prepared, *, round_index, nonce, timeout):
    barrier = asyncio.Barrier(len(prepared))
    departure = time.perf_counter()

    async def one(item):
        await barrier.wait()
        marker = answer_marker(nonce, item['index'] - 1, round_index)
        submit = await _call(
            client, 'POST', f"{item['path']}/answers",
            body={'expected_version': item['version'], 'question_id': item['question_id'],
                  'text': marker},
            key=uuid4().hex, timeout=timeout)
        submit['departure_at'] = departure
        return item, marker, submit

    return await asyncio.gather(*(one(item) for item in prepared))


async def _finish_round(client, triples, *, round_index, max_questions, timeout,
                        max_polls, poll_interval):
    async def observe(item, marker, submit):
        def done(body, item=item):
            status = body.get('status')
            if status in TERMINAL_STATUSES:
                return True
            if status == 'WAITING_FOR_USER':
                return len(_questions(body)) > item['question_events_before']
            return False

        final = await _wait_for(client, item['path'], done, max_polls=max_polls,
                                poll_interval=poll_interval, timeout=timeout)
        return _reconcile(item, marker, submit, final or {'body': {}},
                          round_index=round_index, max_questions=max_questions)

    submits = await asyncio.gather(*(observe(*triple) for triple in triples))
    return {
        'round': round_index,
        'expected_sessions': len(triples),
        'accepted_sessions': sum(1 for row in submits if row['submit_outcome'] == 'accepted'),
        'timeouts': sum(1 for row in submits if row['submit_outcome'] == 'timeout'),
        'environment_failures': sum(1 for row in submits
                                    if row['submit_outcome'] == 'environment_failure'),
        'conflicts': sum(1 for row in submits if row['submit_outcome'] == 'conflict'),
        'submits': submits,
        'passed': all(row['passed'] for row in submits),
    }


def _advance_prepared(prepared, submits, *, round_index, max_questions):
    """Carry the next question/version into the next round; drop completed sessions."""
    if round_index >= max_questions:
        return []
    by_session = {row['session_id']: row for row in submits}
    advanced = []
    for item in prepared:
        row = by_session.get(item['session_id'])
        if row is None or not row['passed'] or row.get('business_status') != 'WAITING_FOR_USER':
            continue
        advanced.append({**item,
                         'question_id': row['next_question_id'],
                         'version': row['session_version'],
                         'question_events_before': row['question_count']})
    return advanced


async def _probe_duplicate(client, *, nonce, timeout, max_polls, poll_interval):
    """Same session, same version, two simultaneous submissions with distinct keys.

    The repository already defines this race as one accepted answer and one
    ``version_conflict`` (the existing PG concurrency test asserts 202/409).
    This probe checks the same contract over HTTP and confirms one answer event.
    """
    prepared, _ = await _prepare_sessions(
        client, nonce=f'{nonce}dup', sessions=1, max_questions=1,
        timeout=timeout, max_polls=max_polls, poll_interval=poll_interval,
        signup=False)
    item = prepared[0]
    marker = answer_marker(nonce, 99, 1)
    body = {'expected_version': item['version'], 'question_id': item['question_id'],
            'text': marker}
    barrier = asyncio.Barrier(2)

    async def submit():
        await barrier.wait()
        return await _call(client, 'POST', f"{item['path']}/answers", body=body,
                           key=uuid4().hex, timeout=timeout)

    pair = await asyncio.gather(submit(), submit())

    def done(snapshot):
        return snapshot.get('status') in TERMINAL_STATUSES

    final = await _wait_for(client, item['path'], done, max_polls=max_polls,
                            poll_interval=poll_interval, timeout=timeout)
    final_body = final['body'] if final and isinstance(final.get('body'), dict) else {}
    answers = [event for event in _answers(final_body)
               if (event.get('payload') or {}).get('text') == marker]
    accepted = [result for result in pair if result['status_code'] == 202]
    conflicts = [result for result in pair
                 if result['status_code'] == 409 and result['code'] == 'version_conflict']
    checks = {
        'one_accepted': len(accepted) == 1,
        'one_version_conflict': len(conflicts) == 1,
        'single_answer_event': len(answers) == 1,
        'single_business_advance': (len(_questions(final_body)) - item['question_events_before']
                                    == (0 if final_body.get('status') == 'COMPLETED' else 1)),
        'terminal_after_duplicate': final_body.get('status') == 'COMPLETED',
    }
    return {
        'session_id': item['session_id'],
        'question_id': item['question_id'],
        'marker': marker,
        'submit_statuses': sorted((result['status_code'] for result in pair
                                   if result['status_code'] is not None)),
        'submit_codes': sorted(result['code'] for result in pair if result['code']),
        'answer_events': len(answers),
        'question_events': len(_questions(final_body)),
        'final_status': final_body.get('status'),
        'checks': checks,
        'passed': all(checks.values()),
    }


def _report_markdown(report):
    runtime = report['runtime']
    verified = runtime.get('verified')
    model = report['model']
    lines = [
        '# Interview HTTP concurrency probe',
        '',
        f"- schema: `{report['schema']}`",
        f"- run: `{report['run_id']}`",
        f"- target: `{report['target']['base_url']}`",
        f"- sessions: `{report['target']['sessions']}` / rounds: `{report['target']['rounds']}`"
        f" / max questions: `{report['target']['max_questions']}`",
        f"- controlled service: `{runtime['controlled']}`",
        f"- simulated: `{runtime['simulated']}`",
        f"- expected runtime: `{json.dumps(runtime['expected'], sort_keys=True)}`",
        f"- verified runtime: `{json.dumps(verified, sort_keys=True) if verified else 'none'}`",
        f"- instance: `{json.dumps(runtime.get('instance'), ensure_ascii=False) if runtime.get('instance') else 'none'}`",
        f"- model provider (expected): `{model['expected_provider']}`; live HTTP calls: "
        f"`{model['live_http_calls'] if model['live_http_calls'] is not None else 'unknown'}` "
        f"({model['measurement']})",
        '',
        '| round | session | submit | accepted ms | business status | business ms | answer | question | terminal | passed |',
        '| ---: | ---: | ---: | ---: | --- | ---: | --- | --- | --- | --- |',
    ]
    for wave in report['rounds']:
        for row in wave['submits']:
            lines.append(
                '| {round} | {session} | {status} | {accept:.3f} | {business} | {business_ms:.3f}'
                ' | {answer} | {question} | {terminal} | {passed} |'.format(
                    round=wave['round'], session=row['index'], status=row['submit_status'],
                    accept=row['accept_latency_ms'], business=row['business_status'],
                    business_ms=row['business_completed_ms'],
                    answer=row['answer_text_matches'], question=row['question_matches'],
                    terminal=row['terminal_matches'], passed=row['passed']))
    duplicate = report.get('duplicate')
    if duplicate:
        lines += ['', f"- duplicate: statuses `{duplicate['submit_statuses']}` codes "
                      f"`{duplicate['submit_codes']}`, answer events `{duplicate['answer_events']}`, "
                      f"passed `{duplicate['passed']}`"]
    lines += ['', f"- checks: `{json.dumps(report['checks'], ensure_ascii=False)}`"]
    if report['failures']:
        lines.append(f"- failures: `{json.dumps(report['failures'], ensure_ascii=False)}`")
    lines += ['', '## Pass conditions', '']
    lines += [f"- {condition}" for condition in report['pass_conditions']]
    lines += ['', f"- limitations: {'; '.join(report['limitations'])}", '']
    return '\n'.join(lines)


def write_report(report, out_dir=None):
    base = Path(out_dir or Path('.private') / 'interview-http-concurrency') / report['run_id']
    base.mkdir(parents=True, exist_ok=True)
    (base / 'report.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (base / 'report.md').write_text(_report_markdown(report), encoding='utf-8')
    return base


def _base_report(base_url, *, sessions, rounds, max_questions, provenance):
    runtime = {'expected': expected_runtime(), 'verified': None, 'controlled': False,
               'simulated': False, 'instance': None}
    runtime.update(provenance or {})
    run_id = runtime.pop('run_id', None) or uuid4().hex
    return {
        'schema': REPORT_SCHEMA,
        'run_id': run_id,
        'started_at': now_iso(),
        'finished_at': None,
        'target': {
            'base_url': base_url,
            'loopback': (urlsplit(base_url).hostname or '').lower() in LOOPBACK_HOSTS,
            'sessions': sessions,
            'rounds': rounds,
            'max_questions': max_questions,
        },
        'runtime': runtime,
        # The probe itself makes no model call.  The scripted Worker's model-call count is
        # not measured here, so it stays unknown instead of claiming a measured zero.
        'model': {
            'expected_provider': 'scripted',
            'live_http_calls': None,
            'live_http_calls_measured': False,
            'measurement': 'not_measured',
            'simulated': runtime['simulated'],
        },
        'user_id': None,
        'rounds': [],
        'duplicate': None,
        'failures': [],
        'checks': {'passed': False},
        'pass_conditions': [
            'every submission returns a 2xx answer acceptance',
            'every session has exactly one answer event carrying its unique synthetic marker '
            'and the submitted question id',
            'every session reaches the expected next question (WAITING_FOR_USER) or COMPLETED',
            'no submission times out and no request returns a 5xx environment failure',
            'the same-version duplicate pair yields one 202 and one 409 version_conflict '
            'with exactly one answer event',
            'the API/Worker pair was started and held by this run on its own loopback port, '
            'or the run is an explicit simulated injection',
        ],
        'limitations': [
            'scripted provider only; no live model usage, latency or quality conclusion',
            'small synthetic sample; not a capacity or production SLO claim',
            'timings use one monotonic clock on the runner and include polling granularity',
            'the controlled entry starts a private API/Worker on a fresh loopback port and '
            'stops them after the run; liveness alone is not a mode proof',
            'synthetic accounts/goals/sessions are left for the trusted test-database cleanup',
        ],
    }


def _finalize_report(report):
    report['finished_at'] = now_iso()
    submits = [row for wave in report['rounds'] for row in wave['submits']]
    runtime = report['runtime']
    checks = {
        'runtime_provenance_ok': bool(runtime.get('controlled') or runtime.get('simulated')),
        'all_rounds_passed': bool(report['rounds']) and all(w['passed'] for w in report['rounds']),
        'all_submissions_accepted': bool(submits) and all(
            row['submit_outcome'] == 'accepted' for row in submits),
        'all_answers_reconciled': bool(submits) and all(
            row['answer_text_matches'] and row['answer_count'] == 1 for row in submits),
        'all_submitted_questions_match': bool(submits) and all(
            row['question_matches'] for row in submits),
        'all_terminal_states_match': bool(submits) and all(
            row['terminal_matches'] for row in submits),
        'no_timeouts': not any(row['submit_outcome'] == 'timeout' for row in submits),
        'no_environment_failures': (
            not any(row['submit_outcome'] == 'environment_failure' for row in submits)
            and not any(failure.get('evidence', {}).get('outcome') == 'environment_failure'
                        for failure in report['failures'])),
        'duplicate_contract_passed': (report['duplicate']['passed']
                                      if report['duplicate'] else True),
        'no_failures': not report['failures'],
    }
    checks['passed'] = all(checks.values())
    report['checks'] = checks
    return report


def _simulated_provenance():
    return {'expected': expected_runtime(), 'verified': None, 'controlled': False,
            'simulated': True, 'instance': None}


async def execute(client, *, sessions=DEFAULT_SESSIONS, rounds=DEFAULT_ROUNDS,
                  max_questions=DEFAULT_MAX_QUESTIONS,
                  request_timeout=DEFAULT_REQUEST_TIMEOUT, max_polls=DEFAULT_MAX_POLLS,
                  poll_interval=DEFAULT_POLL_INTERVAL, duplicate=True,
                  provenance=None):
    """Run the probe against an existing AsyncClient and return the report dict."""
    base_url = str(client.base_url).rstrip('/')
    validate_target(base_url)
    validate_scenario(sessions=sessions, rounds=rounds, max_questions=max_questions,
                      max_polls=max_polls, poll_interval=poll_interval,
                      request_timeout=request_timeout)
    provenance = provenance or _simulated_provenance()
    nonce = provenance.get('run_id') or uuid4().hex
    report = _base_report(
        base_url, sessions=sessions, rounds=rounds, max_questions=max_questions,
        provenance={**provenance, 'run_id': nonce})
    try:
        prepared, user_id = await _prepare_sessions(
            client, nonce=nonce, sessions=sessions, max_questions=max_questions,
            timeout=request_timeout, max_polls=max_polls, poll_interval=poll_interval)
        report['user_id'] = user_id
        for round_index in range(1, rounds + 1):
            if not prepared:
                break
            triples = await _submit_round(client, prepared, round_index=round_index,
                                          nonce=nonce, timeout=request_timeout)
            wave = await _finish_round(client, triples, round_index=round_index,
                                       max_questions=max_questions,
                                       timeout=request_timeout, max_polls=max_polls,
                                       poll_interval=poll_interval)
            report['rounds'].append(wave)
            if not wave['passed']:
                break
            prepared = _advance_prepared(prepared, wave['submits'], round_index=round_index,
                                         max_questions=max_questions)
        if duplicate:
            report['duplicate'] = await _probe_duplicate(
                client, nonce=nonce, timeout=request_timeout, max_polls=max_polls,
                poll_interval=poll_interval)
    except ProbeError as error:
        report['failures'].append(error.as_dict())
    except Exception as error:  # noqa: BLE001 - exported as a test-environment failure
        report['failures'].append({'code': 'probe_exception', 'evidence': {
            'error': type(error).__name__, 'message': str(error)[:200]}})
    return _finalize_report(report)


def run(base_url=None, *, service=None, out_dir=None, transport=None,
        launch_proof=None, **options):
    """Run against a bound service (or explicit test transport); always export a report."""
    timeout = options.get('request_timeout', DEFAULT_REQUEST_TIMEOUT)
    run_id = options.pop('run_id', None) or uuid4().hex
    if service is not None:
        base_url = _normalized_base_url(service.base_url)
        validate_target(base_url)
        origin = service.origin
        provenance = {
            'expected': expected_runtime(),
            'verified': service.verified,
            'controlled': True,
            'simulated': service.simulated,
            'instance': service.instance(),
            'run_id': run_id,
        }
        transport = None
    elif transport is not None:
        if base_url is None:
            raise ValueError('http_concurrency_requires_bound_service')
        base_url = _normalized_base_url(base_url)
        validate_target(base_url)
        origin = base_url
        provenance = {
            'expected': expected_runtime(),
            'verified': None,
            'controlled': False,
            'simulated': True,
            'instance': None,
            'run_id': run_id,
        }
    else:
        base_url = _normalized_base_url(base_url or 'http://127.0.0.1:3100')
        validate_target(base_url)
        provenance = {
            'expected': expected_runtime(),
            'verified': None,
            'controlled': False,
            'simulated': False,
            'instance': None,
            'run_id': run_id,
        }
        reason = ('a config preflight record does not bind a running service; use the '
                  'controlled launcher' if launch_proof is not None
                  else 'start the validated service with run_controlled first')
        report = _base_report(
            base_url, sessions=options.get('sessions', DEFAULT_SESSIONS),
            rounds=options.get('rounds', DEFAULT_ROUNDS),
            max_questions=options.get('max_questions', DEFAULT_MAX_QUESTIONS),
            provenance=provenance)
        report['failures'].append(ProbeError('service_not_bound', reason=reason).as_dict())
        _finalize_report(report)
        path = write_report(report, out_dir)
        return {'report': report, 'output': str(path), 'passed': False}

    async def main():
        async with httpx.AsyncClient(base_url=base_url, transport=transport,
                                     timeout=timeout, trust_env=False) as client:
            client.headers['Origin'] = origin
            return await execute(client, provenance=provenance, **options)

    report = asyncio.run(main())
    path = write_report(report, out_dir)
    return {'report': report, 'output': str(path), 'passed': report['checks']['passed']}


def run_controlled(*, api_config, worker_config, owner_config=None, out_dir=None,
                   app_factory=None, worker_factory=None, startup_timeout=10.0,
                   **options):
    """Start a private test API/Worker, probe its bound address, then stop it."""
    out = Path(out_dir or Path('.private') / 'interview-http-concurrency')
    out.mkdir(parents=True, exist_ok=True)
    run_id = options.pop('run_id', None) or uuid4().hex
    evidence = {
        'schema': 'interview-http-concurrency-service-v1',
        'run_id': run_id,
        'started_at': now_iso(),
        'status': 'starting',
        'api_config_path': str(Path(api_config).resolve()),
        'worker_config_path': str(Path(worker_config).resolve()),
        'owner_config_path': str(Path(
            owner_config if owner_config else Path(api_config).with_name('test-migration.json')
        ).resolve()),
        'base_url': None,
        'port': None,
        'origin': None,
        'verified_runtime': None,
        'simulated': app_factory is not None or worker_factory is not None,
        'instance': None,
        'error': None,
        'output': None,
        'passed': None,
        'stopped_at': None,
    }
    evidence_path = out / 'service.json'
    service = None
    try:
        service = start_test_service(
            api_config=api_config, worker_config=worker_config,
            owner_config=owner_config, app_factory=app_factory,
            worker_factory=worker_factory, startup_timeout=startup_timeout,
            worker_log=out / 'worker.log')
        evidence.update({
            'status': 'running', 'base_url': service.base_url, 'port': service.port,
            'origin': service.origin, 'verified_runtime': service.verified,
            'instance': service.instance(),
        })
        evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + '\n',
                                 encoding='utf-8')
        result = run(service=service, out_dir=out, run_id=run_id, **options)
        report = result['report']
        if not service.alive():
            report['failures'].append(ProbeError(
                'service_exited', **service.exit_evidence()).as_dict())
            _finalize_report(report)
            write_report(report, out)
            result['passed'] = report['checks']['passed']
        evidence.update({'status': 'finished' if result['passed'] else 'failed',
                         'output': result['output'], 'passed': result['passed']})
        return result
    except ProbeError as error:
        evidence.update({'status': 'failed', 'error': error.as_dict(),
                         'verified_runtime': error.evidence.get('verified'),
                         'port': error.evidence.get('port')})
        provenance = {
            'expected': expected_runtime(),
            'verified': error.evidence.get('verified'),
            'controlled': False,
            'simulated': False,
            'instance': None,
            'run_id': run_id,
        }
        report = _base_report(
            evidence.get('base_url') or 'http://127.0.0.1:3100',
            sessions=options.get('sessions', DEFAULT_SESSIONS),
            rounds=options.get('rounds', DEFAULT_ROUNDS),
            max_questions=options.get('max_questions', DEFAULT_MAX_QUESTIONS),
            provenance=provenance)
        report['failures'].append(error.as_dict())
        _finalize_report(report)
        path = write_report(report, out)
        evidence.update({'output': str(path), 'passed': False})
        return {'report': report, 'output': str(path), 'passed': False}
    except Exception as error:  # noqa: BLE001 - startup/probe failure evidence
        wrapped = ProbeError('service_start_failed', reason=type(error).__name__,
                             message=str(error)[:200])
        evidence.update({'status': 'failed', 'error': wrapped.as_dict()})
        provenance = {
            'expected': expected_runtime(), 'verified': None, 'controlled': False,
            'simulated': False, 'instance': None, 'run_id': run_id,
        }
        report = _base_report(
            evidence.get('base_url') or 'http://127.0.0.1:3100',
            sessions=options.get('sessions', DEFAULT_SESSIONS),
            rounds=options.get('rounds', DEFAULT_ROUNDS),
            max_questions=options.get('max_questions', DEFAULT_MAX_QUESTIONS),
            provenance=provenance)
        report['failures'].append(wrapped.as_dict())
        _finalize_report(report)
        path = write_report(report, out)
        evidence.update({'output': str(path), 'passed': False})
        return {'report': report, 'output': str(path), 'passed': False}
    finally:
        if service is not None:
            service.stop()
            evidence['stopped_at'] = now_iso()
        evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + '\n',
                                 encoding='utf-8')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', nargs='?', choices=['run', 'launch-proof'],
                        default='run')
    parser.add_argument('--api-config', type=Path, help='API test Settings JSON')
    parser.add_argument('--worker-config', type=Path, help='Worker test Settings JSON')
    parser.add_argument('--owner-config', type=Path,
                        help='owner migration Settings JSON (default: sibling test-migration.json)')
    parser.add_argument('--proof-out', type=Path,
                        help='where launch-proof writes the config preflight JSON')
    parser.add_argument('--sessions', type=int, default=DEFAULT_SESSIONS)
    parser.add_argument('--rounds', type=int, default=DEFAULT_ROUNDS)
    parser.add_argument('--max-questions', type=int, default=DEFAULT_MAX_QUESTIONS)
    parser.add_argument('--timeout', type=float, default=DEFAULT_REQUEST_TIMEOUT,
                        help='per-request timeout seconds')
    parser.add_argument('--max-polls', type=int, default=DEFAULT_MAX_POLLS)
    parser.add_argument('--poll-interval', type=float, default=DEFAULT_POLL_INTERVAL)
    parser.add_argument('--out', type=Path,
                        default=Path('.private/interview-http-concurrency'))
    parser.add_argument('--skip-duplicate', action='store_true')
    args = parser.parse_args(argv)
    if args.command == 'launch-proof':
        missing = [name for name in ('api_config', 'worker_config', 'proof_out')
                   if getattr(args, name) is None]
        if missing:
            parser.error('launch-proof requires ' + ', '.join('--' + name.replace('_', '-')
                                                              for name in missing))
        from interview_agent.storage.config import Settings
        api = Settings.load(args.api_config)
        proof = build_launch_proof(
            api.origin, args.api_config, args.worker_config, args.owner_config)
        path = write_launch_proof(args.proof_out, proof)
        print(json.dumps({'preflight': str(path), 'run_id': proof['run_id'],
                          'binding': 'none; not a service authorisation',
                          'verified_runtime': proof['verified_runtime']}, ensure_ascii=False))
        return 0
    missing = [name for name in ('api_config', 'worker_config')
               if getattr(args, name) is None]
    if missing:
        parser.error('run requires ' + ', '.join('--' + name.replace('_', '-')
                                                 for name in missing))
    result = run_controlled(
        api_config=args.api_config, worker_config=args.worker_config,
        owner_config=args.owner_config, out_dir=args.out,
        sessions=args.sessions, rounds=args.rounds,
        max_questions=args.max_questions, request_timeout=args.timeout,
        max_polls=args.max_polls, poll_interval=args.poll_interval,
        duplicate=not args.skip_duplicate)
    print(json.dumps({'output': result['output'], 'passed': result['passed'],
                      'checks': result['report']['checks'],
                      'instance': result['report']['runtime'].get('instance')},
                     ensure_ascii=False))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
