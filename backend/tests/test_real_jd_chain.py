"""Real JD A through the real preparation -> confirm -> publish chain (scripted, no paid model).

Diagnostics are recorded per stage, separate from the human reference points:
static role-pack hit, core requirements that have candidates, what the preparation
froze, what the agent actually published, and why anything was missing.
"""
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest

from interview_agent.career.repository import digest
from interview_agent.interviews.catalog import pack
from interview_agent.interviews.jd_coverage import requirements
from test_multistage import by_key, open_session, start
from test_multistage_arms import advance
from test_postgres import client_for, pg_settings, query, signup
from test_worker import worker_settings  # noqa: F401  (fixture)

pytestmark = [pytest.mark.postgres, pytest.mark.redis]
ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / 'fixtures/evaluation/real-jobs'
MANIFEST = json.loads((DIRECTORY / 'manifest.json').read_text(encoding='utf-8'))


def job(identity):
    entry = next(item for item in MANIFEST['jobs'] if item['id'] == identity)
    return entry, (DIRECTORY / entry['text_file']).read_text(encoding='utf-8')


def report(stage, entry, jd, static, plan, published, missing, target_digest=None):
    out = ROOT / 'test-results'
    out.mkdir(exist_ok=True)
    path = out / f"real-jd-chain-{entry['id']}.json"
    path.write_text(json.dumps({
        'schema': 'real-jd-chain-v1', 'job': entry['id'], 'stage': stage,
        'jd_sha256': entry['text_sha256'],
        'target_digest': target_digest,
        'human_reference_points': entry['reference_points'],
        'static_pack': {'clauses': len(static),
                        'with_candidates': sum(1 for row in static if row['candidates']),
                        'core': sum(1 for row in static if row['importance'] == 'core')},
        'plan': {'rows': len(plan), 'core': sum(1 for row in plan if row['importance'] == 'core'),
                 'with_planned_sources': sum(1 for row in plan if row['planned_sources'])},
        'published_question': published,
        'missing_reason': missing,
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    return path


def prepare(client, goal, worker_settings, profile='full', role='ai-application'):
    process = start(client, goal).json()
    return process, open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                                 process_id=process['id'], profile=profile, role=role)


def test_real_jd_a_freezes_the_archived_text_and_publishes_a_question(pg_settings, worker_settings):  # noqa: F811
    entry, jd = job('real-a-agent-dev')
    with client_for(pg_settings[0]) as client:
        client.headers['Origin'] = pg_settings[0].origin
        uid = signup(client)['user']['id']
        goal = client.post('/api/career-goals/', json={'message': '准备AI应用开发岗', 'jd_text': jd,
                          'conditions': {'direction': 'AI应用开发'}},
                          headers={'Idempotency-Key': uuid4().hex}).json()
        try:
            _process, prep = prepare(client, goal, worker_settings)
            plan = prep['plan']
            # 1) the preparation froze exactly the archived JD (same digest as the file text)
            target = {'kind': 'user_jd', 'text': jd,
                      'content_sha256': hashlib.sha256(jd.encode()).hexdigest()}
            frozen = query(pg_settings[1], 'SELECT frozen FROM app.career_interview_preparations '
                                           'WHERE id=%s', (prep['id'],))[0]['frozen']
            assert frozen['preparation_intake']['target_sha256'] == digest(target)
            # 2) the plan covers core requirements of the real JD
            coverage = plan['jd_coverage']
            assert coverage and any(row['importance'] == 'core' for row in coverage)
            # 3) the agent actually publishes a question in this session
            advance(worker_settings, prep['session_id'])
            session = client.get(f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}").json()
            asked = [event for event in session['events'] if event['kind'] == 'question']
            assert asked, 'no question was published'
            published = {'topic_id': asked[0]['payload'].get('topic_id'),
                         'question_id': asked[0]['payload'].get('question_id'),
                         'source': asked[0]['payload'].get('source')}
            static = requirements(jd, pack('ai-application')['topics'])
            path = report('prep-to-first-question', entry, jd, static, coverage, published,
                          None if asked else 'no question published', digest(target))
            assert path.exists()
        finally:
            query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (uid,))


def test_real_jd_b_without_pack_candidates_is_recorded_honestly(pg_settings, worker_settings):  # noqa: F811
    entry, jd = job('real-b-ai-app-java')
    with client_for(pg_settings[0]) as client:
        client.headers['Origin'] = pg_settings[0].origin
        uid = signup(client)['user']['id']
        goal = client.post('/api/career-goals/', json={'message': '准备Java后端岗', 'jd_text': jd,
                          'conditions': {'direction': 'Java后端'}},
                          headers={'Idempotency-Key': uuid4().hex}).json()
        try:
            _process, prep = prepare(client, goal, worker_settings, role='java-backend')
            static = requirements(jd, pack('java-backend')['topics'])
            coverage = prep['plan']['jd_coverage']
            # Completeness only: the real holdout job is not required to have zero matches.
            path = report('prep', entry, jd, static, coverage, None,
                          None if coverage else 'no JD coverage rows')
            data = json.loads(path.read_text(encoding='utf-8'))
            assert data['static_pack']['clauses'] >= 1
            assert data['plan']['rows'] >= 1
            assert data['jd_sha256'] == entry['text_sha256']
        finally:
            query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (uid,))


def test_zero_candidate_counterexample_is_a_controlled_fixture():
    # A non-technical JD must produce clauses without any pack candidate; this is the
    # counterexample the chain has to record honestly, kept out of the real holdout job.
    jd = '岗位职责\n负责办公室行政与报销流程。\n任职要求\n熟练使用 Excel 与邮件。'
    rows = requirements(jd, pack('java-backend')['topics'])
    assert rows
    assert not any(row['candidates'] for row in rows)
