"""Cross-stage dedup: a continuous process does not re-ask the same question verbatim.

Stable identity = question id, or the normalized question text when the id differs
(the same source can be registered twice). The topic is not banned: another question
of the same topic, or a follow-up on the answer, is still allowed. When every
candidate was already asked the round degrades with a recorded reason.
"""
import json

import pytest

from test_multistage import by_key, open_session, start, two_accounts  # noqa: F401
from test_multistage_arms import advance
from test_postgres import pg_settings, query  # noqa: F401
from test_worker import worker_settings  # noqa: F401

pytestmark = [pytest.mark.postgres, pytest.mark.redis]


def asked_questions(pg_settings, session_id):
    return [row['payload'] for row in query(
        pg_settings[1], "SELECT payload FROM app.career_interview_events "
                        "WHERE session_id=%s AND kind='question' ORDER BY seq", (session_id,))]


def test_a_probe_already_asked_in_an_earlier_stage_is_not_repeated():
    """The live leak: after a weak answer the script always asks '<topic>-probe'.

    The opening list filters earlier questions, but the probe branch did not, so
    二面 re-asked 一面's probe (agent-tools-probe in the real D run).
    """
    from interview_agent.interviews.agent import ScriptedInterviewer
    from test_interview_agent import scope

    s = scope(answer='不知道，只加volatile。')
    s['stage'] = {'process_id': 'p-1', 'stage_id': 's-2', 'history_policy': 'continuous',
                  'assessment_type': 'technical_basics', 'policy': {'focus': ['basics']}}
    s['prior_questions'] = [{'question_id': 'java-concurrency-probe',
                             'topic_id': 'java-concurrency',
                             'text': '两个线程都读取到相同旧值，再分别加一写回，会发生什么？如何改进？'}]
    decision = ScriptedInterviewer(s, None).decision
    assert decision.question_id != 'java-concurrency-probe', decision.question_id


def test_the_next_stage_does_not_repeat_the_same_original_question(two_accounts, worker_settings, pg_settings):  # noqa: F811
    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal, history_policy='continuous').json()
    first = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                         process_id=process['id'])
    advance(worker_settings, first['session_id'])
    first_questions = asked_questions(pg_settings, first['session_id'])
    assert first_questions
    client.post(f"/api/career-goals/{goal['id']}/interviews/{first['session_id']}/stop",
                json={'expected_version': client.get(
                    f"/api/career-goals/{goal['id']}/interviews/{first['session_id']}").json()['version']},
                headers={'Idempotency-Key': 'stop-1'})

    second = open_session(client, goal, worker_settings, by_key(process, 'tech-2')['id'],
                          process_id=process['id'])
    advance(worker_settings, second['session_id'])
    payload = query(pg_settings[1], 'SELECT input_payload FROM app.career_interviews WHERE id=%s',
                  (second['session_id'],))[0]['input_payload']
    assert payload.get('prior_questions'), 'the second stage must carry earlier questions'
    from interview_agent.interviews.candidates import _opening_asked, _prior_question_keys
    keys = _prior_question_keys(payload)
    assert _opening_asked(payload['pack']['topics'].get('java-concurrency'), keys), (keys, payload['pack']['topics'].get('java-concurrency', {}).get('questions'))
    second_questions = asked_questions(pg_settings, second['session_id'])
    asked_before = {str(q.get('question_id')) for q in first_questions}
    assert second_questions
    repeated = [q for q in second_questions if str(q.get('question_id')) in asked_before]
    assert not repeated, [q.get('question_id') for q in repeated]
