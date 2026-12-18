"""E2-A2: the funnel collected from a real scripted three-stage run."""
from collections import defaultdict

import pytest

from interview_agent.evaluation.wiki_funnel import same_topic_variants_survive, summarize
from interview_agent.evaluation.wiki_funnel_collect import collect
from test_multistage import by_key, open_session, start, two_accounts  # noqa: F401  (fixture)
from test_multistage_arms import advance
from test_postgres import pg_settings, query  # noqa: F401
from test_worker import worker_settings  # noqa: F401

pytestmark = [pytest.mark.postgres, pytest.mark.redis]
ANSWERS = {'java-concurrency': 'volatile 只保证可见性，count++ 是复合操作。',
           'agent-tools': '服务端还要校验资源归属、权限、预算和最终提交。',
           'sql-isolation': 'Read Committed 下每条语句取一次快照。'}


def test_the_eight_nodes_are_collected_from_a_three_stage_run(two_accounts, worker_settings, pg_settings):  # noqa: F811
    client, goal, _second, _uid2 = two_accounts
    process = client.post(f"/api/career-goals/{goal['id']}/interview-processes",
                          json={'expected_version': goal['version']},
                          headers={'Idempotency-Key': 'e2-funnel-1'}).json()
    for key in ('tech-1', 'tech-2', 'tech-3'):
        prep = open_session(client, goal, worker_settings, by_key(process, key)['id'],
                            process_id=process['id'])
        advance(worker_settings, prep['session_id'])
        session = client.get(f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}").json()
        asked = [event for event in session['events'] if event['kind'] == 'question'][-1]
        text = ANSWERS.get(asked['payload'].get('topic_id'), '我会说明背景、验证方式与取舍。')
        assert client.post(f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}/answers",
                           json={'expected_version': session['version'], 'question_id': asked['id'],
                                 'text': text},
                           headers={'Idempotency-Key': f'e2-ans-{key}'}).status_code == 202
        advance(worker_settings, prep['session_id'])
        client.post(f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}/stop",
                    json={'expected_version': client.get(
                        f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}").json()['version']},
                    headers={'Idempotency-Key': f'e2-stop-{key}'})

    sessions = query(pg_settings[1], "select id, input_payload, status from app.career_interviews "
                                    "where goal_id=%s and input_payload#>>'{stage,process_id}'=%s "
                                    'order by created_at', (goal['id'], process['id']))
    ids = [row['id'] for row in sessions]
    runs = query(pg_settings[1], 'select session_id, result from app.career_interview_runs '
                                 'where session_id = any(%s)', (ids,))
    runs_by_session = defaultdict(list)
    for row in runs:
        runs_by_session[str(row['session_id'])].append(row)
    questions = query(pg_settings[1], "select session_id, payload from app.career_interview_events "
                                      "where session_id = any(%s) and kind='question'", (ids,))
    questions_by_session = defaultdict(dict)
    for row in questions:
        questions_by_session[str(row['session_id'])][row['payload'].get('topic_id')] = row['payload']

    events = collect(process['id'], sessions, runs_by_session, questions_by_session)
    result = summarize(events)
    assert result['cases'] >= 3
    assert result['reached']['L7_published'] >= 3
    # Every published question carries a resolvable source pointer.
    assert result['evidence_trace_completeness'] == 1.0
    assert 'UNEXPLAINED_DROP' not in result['reasons']
    assert result['tool_use_yield'] is not None
    # A same-topic Wiki variant is not killed by cross-stage dedup.
    variants = same_topic_variants_survive(events)
    assert variants and max(variants.values()) >= 1
