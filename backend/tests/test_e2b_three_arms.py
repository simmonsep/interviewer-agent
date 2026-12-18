"""E2-B checklist 1: three isolated arms (W0 empty, W1 private bank, W2 published Wiki).

Every arm has its own synthetic account, goal and checkpoint thread, and runs the
same generated-question plan through the same worker path. Only the source
configuration differs: nothing (W0), a selected private bank (W1) or an already
published Wiki version (W2). TTFQ is measured around the session opening, and the
8-node funnel is collected from the stored rows of each arm.
"""
import json
import time
from collections import defaultdict
from pathlib import Path

import pytest

from interview_agent.evaluation.wiki_funnel import summarize
from interview_agent.evaluation.wiki_funnel_collect import collect
from test_interview_prep_planning import run_mock_plan
from test_interview_wiki import goal_for, items, review, start, with_source
from test_postgres import arun, client_for, pg_settings, query, signup
from test_question_banks import imported, selected
from test_worker import worker_settings  # noqa: F401

pytestmark = [pytest.mark.postgres, pytest.mark.redis]
CORE_QUESTION = '中断前已经把请求写入存储，恢复时如何避免重复写入？'
EVIDENCE = Path(__file__).resolve().parents[2] / 'test-results' / 'e2b-three-arms.json'
PLAN = {'generated_questions': [{'title': '中断恢复', 'question': CORE_QUESTION,
                                'probe': '哪一步适合检查幂等键？',
                                'target_quote': '中断恢复',
                                'source_id': 'offline-topic',
                                'source_quote': '离线参考：中断恢复要处理重复写入。'}]}


def first_question(client, goal, session_id):
    payload = client.get(f"/api/career-goals/{goal['id']}/interviews/{session_id}").json()
    questions = [event for event in payload['events'] if event['kind'] == 'question']
    return questions[0]['payload'] if questions else None


def funnel_for(settings, session_id, process_id):
    sessions = query(settings[1], 'select id, input_payload, status from app.career_interviews '
                                 'where id=%s', (session_id,))
    runs = query(settings[1], 'select session_id, result from app.career_interview_runs '
                             'where session_id=%s', (session_id,))
    runs_by_session = defaultdict(list)
    for row in runs:
        runs_by_session[str(row['session_id'])].append(row)
    questions = query(settings[1], "select session_id, payload from app.career_interview_events "
                                  "where session_id=%s and kind='question'", (session_id,))
    questions_by_session = defaultdict(dict)
    for row in questions:
        questions_by_session[str(row['session_id'])][row['payload'].get('topic_id')] = row['payload']
    return summarize(collect(process_id, sessions, runs_by_session, questions_by_session))


def test_the_three_arms_isolate_their_source_and_keep_traceability(worker_settings, pg_settings, tmp_path):  # noqa: F811
    sources, ttfq, funnels = {}, {}, {}
    for arm in ('W0', 'W1', 'W2'):
        with client_for(pg_settings[0]) as client:
            client.headers['Origin'] = pg_settings[0].origin
            signup(client)  # one synthetic account per arm
            goal = goal_for(client)
            extra = {}
            if arm == 'W1':
                bank = imported(client, {'schema_version': 1, 'name': '核心题库', 'items': [
                    {'item_id': 'core-1', 'roles': ['ai-application'], 'kind': 'short_answer',
                     'title': '中断恢复', 'question': CORE_QUESTION,
                     'reference': '用幂等键与结果表核对。'}]})
                extra = {'question_banks': selected(bank)}
            if arm == 'W2':
                prepared = with_source(client, pg_settings[1], worker_settings, goal, tmp_path,
                                       wording=CORE_QUESTION)
                draft_session = start(client, worker_settings, goal, prepared)
                version = client.get(f"/api/career-goals/{goal['id']}/interviews/"
                                     f"{draft_session['id']}").json()['version']
                assert client.post(f"/api/career-goals/{goal['id']}/interviews/"
                                   f"{draft_session['id']}/stop",
                                   json={'expected_version': version},
                                   headers={'Idempotency-Key': 'e2b-stop'}).status_code == 200
                assert review(client, items(client)[0], 'publish').status_code == 200
            prepared = run_mock_plan(worker_settings, pg_settings[1], client, goal, tmp_path,
                                     json.dumps(PLAN), requests=[], role='ai-application',
                                     profile='full', use_resume=False, **extra)
            assert prepared['status'] == 'WAITING_FOR_USER', prepared.get('error_code')
            started = time.perf_counter()
            session = start(client, worker_settings, goal, prepared)
            ttfq[arm] = round((time.perf_counter() - started) * 1000, 1)
            sources[arm] = (first_question(client, goal, session['id']) or {}).get('source')
            process_id = query(pg_settings[1], "select input_payload#>>'{stage,process_id}' as p "
                                              'from app.career_interviews where id=%s',
                               (session['id'],))
            funnels[arm] = funnel_for(pg_settings, session['id'],
                                      process_id[0]['p'] if process_id else None)
    EVIDENCE.parent.mkdir(exist_ok=True)
    EVIDENCE.write_text(json.dumps({'sources': sources, 'ttfq_ms': ttfq,
                                   'funnel_trace_completeness': {arm: value['evidence_trace_completeness']
                                                                 for arm, value in funnels.items()}},
                                  ensure_ascii=False, indent=2), encoding='utf-8')
    # Hard assertions: the three source paths are distinct and come from the three arms.
    assert sources == {'W0': 'jd_generated', 'W1': 'private_bank', 'W2': 'wiki_reused'}, sources
    # Every published question is traceable; not every authorized topic must be published.
    assert all(funnels[arm]['evidence_trace_completeness'] == 1.0 for arm in ('W0', 'W1', 'W2'))
    assert funnels['W2']['evidence_trace_completeness'] == 1.0
    assert all(value > 0 for value in ttfq.values())
