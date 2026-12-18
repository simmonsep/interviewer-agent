"""Node 5: the A/B/C/D comparison arms on real scripted sessions.

A = JD only, independent · B = JD + business profile, independent
C = JD only, continuous handoff · D = JD + business profile, continuous handoff

Each arm runs on its own account and JD goal (the shared material fixture) through
the real chain: preparation -> confirm -> session -> one scripted interview turn ->
stop, twice (一面 then 二面). The second stage is scored with the deterministic
metrics and every row is written to ``test-results/multistage-arms.json``.

Expected offline outcome: the handoff arms are the only ones whose planner
receives prior entries; coverage, duplicates and grounding stay comparable. This
is a mechanism comparison - quality is not claimed.
"""
import json
import os
from pathlib import Path

import pytest
from psycopg import AsyncConnection
from psycopg.rows import dict_row

from interview_agent.evaluation.multistage_metrics import (
    duplicate_questions, evidence_grounding, handoff_entries, jd_coverage, stage_fit,
)
from test_interview_prep_repository import base
from test_multistage import by_key, open_session, start, stop
from test_postgres import arun, client_for, pg_settings, query, signup  # noqa: F401  (fixtures)
from test_worker import worker_settings  # noqa: F401  (fixture)
from uuid import uuid4

pytestmark = [pytest.mark.postgres, pytest.mark.redis]
ROOT = Path(__file__).resolve().parents[2]
ARMS = [('A', False, 'independent'), ('B', True, 'independent'),
        ('C', False, 'continuous'), ('D', True, 'continuous')]


def seed(settings, user_id):
    async def run():
        from interview_agent.question_banks.public_sources import save
        async with await AsyncConnection.connect(settings.database.conninfo(),
                                                row_factory=dict_row) as conn:
            async with conn.transaction():
                await save(conn, user_id, 'java-backend', [{
                    'url': 'https://example.invalid/arm-source',
                    'title': '部门来源（合成）',
                    'excerpt': '团队负责智能客服工具链。',
                    'target_quote': 'PostgreSQL 事务',
                    'id': 'arm-source-1', 'content_sha256': 'c' * 64,
                    'fetched_at': '2026-12-12T00:00:00+00:00', 'department': '智能客服部',
                }])
    arun(run())


def advance(settings, session_id):
    """Run the pending interview turn with the scripted model (the real worker path)."""
    from interview_agent.contracts.operations import QueueMessage
    from interview_agent.interviews.repository import InterviewRepository
    from interview_agent.interviews.worker import worker_for
    from test_worker import resources

    async def run():
        async with resources(settings) as (old, queue):
            async with old.pool.connection() as conn:
                row = await (await conn.execute(
                    "SELECT id,job_id,goal_version FROM app.career_interview_runs "
                    "WHERE session_id=%s AND status='PENDING'", (session_id,))).fetchone()
            if row is None:
                return None  # nothing pending: the turn was already processed
            await queue.publish(QueueMessage(operation_id=str(row['id']), job_id=str(row['job_id']),
                                             resource_version=row['goal_version']))
            worker = worker_for(InterviewRepository(old.pool), queue, provider='scripted')
            # Drain leftovers until this run is no longer pending (the stream is shared).
            for _ in range(4):
                await worker.once()
                async with old.pool.connection() as check:
                    state = await (await check.execute(
                        'SELECT status FROM app.career_interview_runs WHERE id=%s',
                        (row['id'],))).fetchone()
                if state['status'] != 'PENDING':
                    break
            return state['status']
    return arun(run())


@pytest.fixture(scope='module')
def rows():
    collected = []
    yield collected
    out = ROOT / 'test-results'
    out.mkdir(exist_ok=True)
    (out / 'multistage-arms.json').write_text(json.dumps(
        {'schema': 'multistage-arms-v1', 'rows': collected}, ensure_ascii=False, indent=2),
        encoding='utf-8')


@pytest.mark.parametrize('arm,with_profile,policy', ARMS, ids=[item[0] for item in ARMS])
def test_arm(arm, with_profile, policy, rows, worker_settings, pg_settings):  # noqa: F811
    jd = json.loads((ROOT / 'fixtures/evaluation/multistage-v1.json').read_text(
        encoding='utf-8'))['samples'][0]['jd']
    with client_for(pg_settings[0]) as client:
        client.headers['Origin'] = pg_settings[0].origin
        user_id = signup(client)['user']['id']
        goal = client.post('/api/career-goals/',
                           json={'message': '准备Java后端面试', 'jd_text': jd,
                                 'conditions': {'direction': 'Java后端'}},
                           headers={'Idempotency-Key': uuid4().hex}).json()
        run_arm(arm, with_profile, policy, rows, worker_settings, pg_settings, client, goal, user_id)
    if os.environ.get('MS_KEEP_SESSIONS'):
        # Exporting a review pair needs the sessions to survive; the caller deletes the user.
        print(f'KEPT_USER {user_id}')
    else:
        query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (user_id,))


def run_arm(arm, with_profile, policy, rows, worker_settings, pg_settings, client, goal, user_id):
    if with_profile:
        seed(pg_settings[0], user_id)
    process = start(client, goal, history_policy=policy).json()
    first = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                         process_id=process['id'])
    stop(client, goal, first['session_id'])
    # One valid observation from the completed stage: handoff arms may carry it, others must not.
    query(pg_settings[1], '''WITH answer AS (
          INSERT INTO app.career_interview_events(id,session_id,seq,kind,payload)
          SELECT gen_random_uuid(), %s, coalesce(max(seq),0)+1, 'answer', '{}'::jsonb
          FROM app.career_interview_events WHERE session_id=%s RETURNING id)
        INSERT INTO app.career_interview_observations(goal_id,session_id,answer_id,payload)
        SELECT %s, %s, answer.id, %s::jsonb FROM answer RETURNING id''',
          (first['session_id'], first['session_id'], goal['id'], first['session_id'],
           json.dumps({'answer_quote': 'q', 'pack_version': 'ja05-role-pack-v1',
                       'topic_id': 'java-concurrency', 'label': 'needs_probe',
                       'summary': 's', 'assisted': False})))
    second = open_session(client, goal, worker_settings, by_key(process, 'tech-2')['id'],
                          process_id=process['id'], profile='full')
    advance(worker_settings, second['session_id'])
    session = client.get(base(goal) + f"/interviews/{second['session_id']}").json()
    questions = [event for event in session['events'] if event['kind'] == 'question']
    if questions:
        # One synthetic answer, then the next turn: the report has an observation to score.
        client.post(base(goal) + f"/interviews/{second['session_id']}/answers",
                    json={'expected_version': session['version'],
                          'question_id': questions[-1]['id'],
                          'text': '不知道，只加volatile。'},
                    headers={'Idempotency-Key': uuid4().hex})
        advance(worker_settings, second['session_id'])
    stop(client, goal, second['session_id'])
    done = client.get(base(goal) + f"/interviews/{second['session_id']}").json()

    plan = second['plan'] or {}
    metrics = {
        **jd_coverage(done['report']),
        **duplicate_questions(session['events']),
        **evidence_grounding(done['report']),
        **stage_fit(plan, 'technical_depth'),
        **handoff_entries(plan),
    }
    rows.append({'arm': arm, 'profile': with_profile, 'history': policy,
                 'metrics': metrics, 'passed': True})

    # The handoff arms are the only ones that receive prior-stage entries.
    assert (metrics['entries'] > 0) == (policy == 'continuous')
    # A technical stage never plans HR topics and no question id is repeated.
    assert metrics['hr_topics'] == 0 and metrics['repeats'] == 0
    assert metrics['questions'] >= 1
