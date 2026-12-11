"""Synthetic browser-fixture preparation and offline research Worker.

The three main-chain Playwright scripts in OC-20 need two kinds of data that the
product API does not create by itself:

* two accounts with known synthetic credentials (``workbench-full-flow`` signs in
  and ``public-sources-panel`` reuses an existing account);
* one stored public experience fragment for the public-sources panel.

The full-flow script also expects ``run.result.origin == 'offline_fixture'``.
The product research Worker defaults to ``source_live``, so this module supplies
an explicit ``research-worker`` entry that reuses the production Worker, the
production ``ResearchRepository`` and ``fixtures/career-research/http.json``.
No online search, real account or model is used.

Trusted-side shape (run after the test API and Vite server are up)::

    PYTHONPATH=backend/src python -m interview_agent.evaluation.browser_fixture prepare \
        --api-config /path/test.json --worker-config /path/test-worker.json \
        --out .private/oc28-browser

    # In separate terminals, reuse the existing product entries:
    python -m interview_agent.api --config /path/test.json
    python -m interview_agent.career.worker --config /path/test-worker.json --provider scripted
    python -m interview_agent.materials.worker --config /path/test-worker.json --provider scripted
    python -m interview_agent.interview_prep.worker --config /path/test-worker.json --provider scripted
    python -m interview_agent.interviews.worker --config /path/test-worker.json --provider scripted
    PYTHONPATH=backend/src python -m interview_agent.evaluation.browser_fixture research-worker \
        --worker-config /path/test-worker.json

    pnpm --dir apps/web dev

Then source ``fixture.env`` and run the three scripts. The preparation command
writes only synthetic credentials under ``.private``; do not commit that file.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shlex
import sys
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import httpx

from interview_agent.resources import resource_root

SCHEMA = 'interview-browser-fixture-v1'
BROWSER_BASE = 'http://127.0.0.1:5174'
API_ORIGIN = 'http://127.0.0.1:3100'
SOURCE_TITLE = '合成公开面经'
SOURCE_EXCERPT = '这一轮要求我结合日志分别定位工具选择、参数生成与外部执行三个阶段的问题。'
SOURCE_TARGET = '负责 Agent 评测并定位故障阶段。'
SOURCE_URL = 'https://www.nowcoder.com/discuss/280001'
SOURCE_ROLE = 'ai-application'


def _database(value):
    return getattr(value, 'database', value)


def validate_fixture_settings(api, worker=None):
    """Refuse anything but the isolated loopback test pair before writing rows."""
    if api.mode != 'test' or _database(api).dbname != 'py_interview_test':
        raise ValueError('browser_fixture_requires_test_database')
    if api.origin != API_ORIGIN:
        raise ValueError('browser_fixture_requires_loopback_api_origin')
    if api.assessment_mode != 'scripted':
        raise ValueError('browser_fixture_requires_scripted_assessment')
    if worker is None:
        return
    if worker.mode != 'test' or _database(worker).dbname != 'py_interview_test':
        raise ValueError('browser_fixture_requires_test_worker_database')
    if (worker.database.host, worker.database.port) != (
            _database(api).host, _database(api).port):
        raise ValueError('browser_fixture_api_and_worker_database_mismatch')
    if worker.redis.db != 1:
        raise ValueError('browser_fixture_requires_test_redis_db_1')
    if worker.assessment_mode != 'scripted':
        raise ValueError('browser_fixture_requires_scripted_worker')


def fixture_source():
    """One synthetic public fragment that satisfies the Wiki draft quote contract."""
    return {
        'id': 'oc28-public-experience',
        'title': SOURCE_TITLE,
        'url': SOURCE_URL,
        'excerpt': SOURCE_EXCERPT,
        'target_quote': SOURCE_TARGET,
        'content_sha256': sha256(SOURCE_EXCERPT.encode('utf-8')).hexdigest(),
        'fetched_at': '2026-12-07T00:00:00+00:00',
        'catalog_id': 'mj-oc28-2800',
        'catalog_url': 'https://mianstack.com/interview/mj-oc28-2800',
        'read_url': 'https://mianstack.com/interview/mj-oc28-2800/?view=questions',
    }


def _research_fixture():
    return json.loads((resource_root() / 'fixtures/career-research/http.json').read_text(
        encoding='utf-8'))


def fixture_replay(request):
    """Replay the checked-in synthetic job list/details; no network is opened."""
    fixture = _research_fixture()
    if request.method == 'POST':
        return httpx.Response(200, json=fixture['list'])
    identity = request.url.params.get('id')
    detail = fixture['details'].get(identity)
    if detail is None:
        return httpx.Response(404, json={'error': 'synthetic_detail_missing'})
    return httpx.Response(200, json=detail)


def _account(email, password, name):
    return {'name': name, 'email': email, 'password': password}


def _sign_up(client, account):
    response = client.post('/api/auth/sign-up/email', json=account)
    if response.status_code >= 400:
        raise RuntimeError(f'synthetic_signup_failed_{response.status_code}')
    body = response.json()
    user_id = (body.get('user') or {}).get('id')
    if not user_id:
        raise RuntimeError('synthetic_signup_missing_user_id')
    return user_id


def _seed_public_source(api, user_id, source):
    from psycopg import AsyncConnection

    from interview_agent.question_banks.public_sources import save

    async def run():
        async with await AsyncConnection.connect(_database(api).conninfo()) as conn:
            async with conn.transaction():
                await save(conn, user_id, SOURCE_ROLE, [source])
                row = await (await conn.execute(
                    'SELECT id FROM app.interview_public_sources '
                    'WHERE user_id=%s AND url=%s ORDER BY id DESC LIMIT 1',
                    (user_id, source['url']))).fetchone()
                if row is None:
                    raise RuntimeError('synthetic_public_source_not_saved')
                return str(row[0])

    return asyncio.run(run(), loop_factory=asyncio.SelectorEventLoop)


def _prepare_accounts(client, *, run_id, seed):
    suffix = run_id[:12]
    password = f'Synthetic-{suffix}-42!'
    full = _account(f'oc28-{suffix}-full@example.com', password, 'OC-28 合成主链账号')
    sources = _account(f'oc28-{suffix}-sources@example.com', password, 'OC-28 合成来源账号')
    full_id = _sign_up(client, full)
    sources_id = _sign_up(client, sources)
    source = fixture_source()
    source_id = seed(sources_id, source)
    return {
        'full_flow': {'email': full['email'], 'password': password, 'user_id': full_id},
        'public_sources': {'email': sources['email'], 'password': password,
                           'user_id': sources_id},
        'public_source': {'id': source_id, **{key: source[key] for key in (
            'title', 'url', 'excerpt', 'target_quote', 'catalog_id', 'catalog_url',
            'read_url')}},
    }


def environment(prepared):
    full = prepared['accounts']['full_flow']
    sources = prepared['accounts']['public_sources']
    return {
        'SELECTED_JOB_FIXTURE': json.dumps({
            'email': full['email'], 'password': full['password'],
            'out': prepared['outputs']['full_flow'],
        }, ensure_ascii=False),
        'PUBLIC_SOURCES_BASE': BROWSER_BASE,
        'PUBLIC_SOURCES_EMAIL': sources['email'],
        'PUBLIC_SOURCES_PASSWORD': sources['password'],
        'OC18_BASE': BROWSER_BASE,
        'OC18_OUTPUT': prepared['outputs']['oc18'],
    }


def _write_fixture_files(out_dir, prepared):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / 'fixture.json').write_text(
        json.dumps(prepared, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    lines = ['# OC-28 synthetic browser fixture; source this in the trusted shell.']
    for key, value in prepared['environment'].items():
        lines.append(f'export {key}={shlex.quote(value)}')
    (out_dir / 'fixture.env').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def prepare(api, *, run_id=None, out_dir=None, client=None, seed=None):
    """Create the two synthetic accounts and the public fragment; return the fixture."""
    validate_fixture_settings(api)
    run_id = run_id or uuid4().hex
    base = Path(out_dir or Path('.private') / 'oc28-browser')
    outputs = {
        'full_flow': str((base / 'full-flow').resolve()),
        'oc18': str((base / 'oc18-materials').resolve()),
    }
    for path in outputs.values():
        Path(path).mkdir(parents=True, exist_ok=True)
    seed = seed or (lambda user_id, source: _seed_public_source(api, user_id, source))

    if client is None:
        from fastapi.testclient import TestClient

        from interview_agent.api.app import create_app

        with TestClient(create_app(api), base_url=api.origin,
                        raise_server_exceptions=False,
                        backend_options={'loop_factory': asyncio.SelectorEventLoop}) as created:
            created.headers['Origin'] = api.origin
            accounts = _prepare_accounts(created, run_id=run_id, seed=seed)
    else:
        accounts = _prepare_accounts(client, run_id=run_id, seed=seed)

    prepared = {
        'accounts': {key: accounts[key] for key in ('full_flow', 'public_sources')},
        'public_source': accounts['public_source'],
    }
    prepared.update({
        'schema': SCHEMA,
        'run_id': run_id,
        'api_origin': api.origin,
        'browser_base': BROWSER_BASE,
        'outputs': outputs,
    })
    prepared['environment'] = environment(prepared)
    _write_fixture_files(base, prepared)
    return prepared


async def _run_research_worker(worker, *, once=False):
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    from interview_agent.career.research_repository import ResearchRepository
    from interview_agent.career.research_worker import worker_for
    from interview_agent.worker.queue import OutboxDispatcher, QueueTransport

    pool = AsyncConnectionPool(worker.database.conninfo(), open=False,
                               kwargs={'row_factory': dict_row})
    redis = worker.redis.connect()
    try:
        await pool.open(wait=True)
        queue = QueueTransport(redis, worker.stream + ':research')
        repo = ResearchRepository(pool)
        consumer = worker_for(
            repo, queue, provider='scripted', origin='offline_fixture',
            inner_factory=lambda: httpx.MockTransport(fixture_replay))
        while True:
            await OutboxDispatcher(repo, queue).dispatch()
            await consumer.once()
            if once:
                return
            await asyncio.sleep(.5)
    finally:
        await redis.aclose()
        await pool.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    prep = commands.add_parser('prepare', help='create synthetic accounts and a public fragment')
    prep.add_argument('--api-config', type=Path, required=True)
    prep.add_argument('--worker-config', type=Path)
    prep.add_argument('--out', type=Path, default=Path('.private/oc28-browser'))
    research = commands.add_parser(
        'research-worker', help='run the research Worker against the offline fixture')
    research.add_argument('--worker-config', type=Path, required=True)
    research.add_argument('--once', action='store_true')
    args = parser.parse_args(argv)

    from interview_agent.storage.config import Settings
    from interview_agent.worker.config import WorkerSettings

    if args.command == 'prepare':
        api = Settings.load(args.api_config)
        worker = WorkerSettings.load(args.worker_config) if args.worker_config else None
        validate_fixture_settings(api, worker)
        prepared = prepare(api, out_dir=args.out)
        print(json.dumps({
            'fixture': str((Path(args.out) / 'fixture.json').resolve()),
            'environment': str((Path(args.out) / 'fixture.env').resolve()),
            'run_id': prepared['run_id'],
            'accounts': prepared['accounts'],
            'public_source': prepared['public_source'],
            'env': prepared['environment'],
        }, ensure_ascii=False))
        return 0

    worker = WorkerSettings.load(args.worker_config)
    validate_fixture_settings(worker, worker)
    asyncio.run(_run_research_worker(worker, once=args.once),
                 loop_factory=asyncio.SelectorEventLoop)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
