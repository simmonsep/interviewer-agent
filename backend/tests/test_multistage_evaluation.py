"""Node 5: repeatable offline evaluation over the frozen multi-stage samples.

What it checks per sample (only stored rows and published text count):
- the business profile scope (department / company / JD-only with labelled simulation);
- every cited source resolves back to a real row of this account (permission recheck);
- after a source is withdrawn, a new profile drops it and the old one is marked withdrawn;
- the same inputs produce the same content hash (determinism).

A JSON report is written to ``test-results/multistage-eval.json`` (ignored by git), so a
run is one command and its per-sample rows can be archived as evidence. Quality of the
questions is NOT measured here; that needs a real model arm.
"""
import json
from pathlib import Path

import pytest
from psycopg import AsyncConnection

from interview_agent.business_profile import build, digest, references
from interview_agent.question_banks.public_sources import save
from test_postgres import arun, client_for, pg_settings, query, signup

pytestmark = pytest.mark.postgres

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = json.loads((ROOT / 'fixtures/evaluation/multistage-v1.json').read_text(encoding='utf-8'))


def seed_source(settings, user_id, sample):
    """Store one synthetic source through the product's own save() and return its rows."""
    async def run():
        from psycopg.rows import dict_row
        async with await AsyncConnection.connect(settings.database.conninfo(),
                                                row_factory=dict_row) as conn:
            async with conn.transaction():
                await save(conn, user_id, 'java-backend', [{
                    'url': f"https://example.invalid/{sample['id']}",
                    'title': f"{sample['id']} 来源",
                    'excerpt': '团队负责订单与支付链路，Agent 工具链由平台组维护。',
                    'target_quote': 'PostgreSQL 事务',
                    'id': f"eval-{sample['id']}",
                    'content_sha256': 'c' * 64,
                    'fetched_at': '2026-12-12T00:00:00+00:00',
                    'department': sample['department'],
                }])
            return await (await conn.execute(
                'SELECT * FROM app.interview_public_sources WHERE user_id=%s', (user_id,))).fetchall()
    return arun(run())


def recheck_references(settings, user_id, profile):
    async def run():
        async with await AsyncConnection.connect(settings.database.conninfo()) as conn:
            return await references(conn, user_id, profile)
    return arun(run())


@pytest.fixture(scope='module')
def report():
    rows = []
    yield rows
    out = ROOT / 'test-results'
    out.mkdir(exist_ok=True)
    (out / 'multistage-eval.json').write_text(json.dumps({
        'schema': 'multistage-eval-report-v1',
        'samples': SAMPLES['version'],
        'rows': rows,
        'passed': sum(1 for row in rows if row['passed']),
        'failed': sum(1 for row in rows if not row['passed']),
    }, ensure_ascii=False, indent=2), encoding='utf-8')


@pytest.mark.parametrize('sample', SAMPLES['samples'], ids=[s['id'] for s in SAMPLES['samples']])
def test_frozen_sample(sample, pg_settings, report):  # noqa: F811
    settings = pg_settings[0]
    target = {'kind': 'user_jd', 'title': '合成 JD', 'requirements': sample['jd'],
              'source_url': f"https://example.invalid/{sample['id']}", 'content_sha256': 'a' * 64}
    checks = {}
    with client_for(settings) as client:
        client.headers['Origin'] = settings.origin
        user_id = signup(client)['user']['id']
    try:
        sourced = seed_source(settings, user_id, sample) if sample['has_source'] else []
        profile = build(target, sourced)
        checks['deterministic'] = digest(profile) == digest(build(target, sourced))

        scopes = {fact['scope'] for fact in profile['facts'] if fact['source_kind'] == 'public_source'}
        expected = sample['expect']['profile_scope']
        checks['profile_scope'] = (
            'department' in scopes if expected == 'department'
            else ('company' in scopes and 'department' not in scopes) if expected == 'company'
            else not sourced)
        if 'simulated' in sample['expect']:
            checks['simulated'] = len(profile['simulated']) == sample['expect']['simulated']
        if 'simulated_min' in sample['expect']:
            checks['simulated'] = len(profile['simulated']) >= sample['expect']['simulated_min']
            checks['simulated_labelled'] = all(item['label'].startswith('模拟')
                                              for item in profile['simulated'])
        if sourced:
            refs = recheck_references(settings, user_id, profile)
            checks['references_resolve'] = bool(refs) and all(ref['current'] for ref in refs)
            if sample.get('withdraw_after_build'):
                query(pg_settings[1], 'UPDATE app.interview_public_sources '
                                      'SET withdrawn_at=clock_timestamp() WHERE user_id=%s RETURNING id',
                      (user_id,))
                after = recheck_references(settings, user_id, profile)
                checks['old_refs_marked_withdrawn'] = all(ref['withdrawn'] for ref in after)
                fresh = query(pg_settings[1], 'SELECT * FROM app.interview_public_sources '
                                              'WHERE user_id=%s AND withdrawn_at IS NULL', (user_id,))
                checks['new_profile_excludes_source'] = not any(
                    fact['source_kind'] == 'public_source' for fact in build(target, fresh)['facts'])
        report.append({'id': sample['id'], 'split': sample['split'], 'checks': checks,
                       'passed': all(checks.values())})
        assert all(checks.values()), checks
    finally:
        query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (user_id,))
