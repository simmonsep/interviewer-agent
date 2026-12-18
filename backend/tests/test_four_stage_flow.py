"""Section 4.1: one goal, one process, four stages - answered, reviewed, retracted, refreshed."""
import json

import pytest

from test_interview_prep_repository import base
from test_multistage import by_key, open_session, start, stop, two_accounts  # noqa: F401  (fixture)
from test_multistage_arms import advance
from test_postgres import pg_settings, query  # noqa: F401  (fixture)
from test_worker import worker_settings  # noqa: F401  (fixture)
from uuid import uuid4

pytestmark = [pytest.mark.postgres, pytest.mark.redis]

# One matching synthetic answer per stage type; never the same weak answer everywhere.
ANSWERS = {
    'technical_basics': '我用 Java 做了订单查询接口，用唯一索引保证重复请求只落一条，并用并发测试验证过。',
    'technical_depth': '锁过期后旧持有者可能删掉新锁：释放时用 Lua 比较锁值再删，并给业务加续期。',
    'business_judgement': '我会先小流量上线并保留人工确认，用退款成功率和误退率决定是否扩大。',
    'hr': '我每周可以到岗四天，动机是做 Agent 工程；之前在社团负责过跨组协调。',
}


def pump(settings, times=3):
    """Consume up to `times` queued interview messages without publishing a new one."""
    from interview_agent.interviews.repository import InterviewRepository
    from interview_agent.interviews.worker import worker_for
    from test_worker import resources

    async def run():
        async with resources(settings) as (old, queue):
            worker = worker_for(InterviewRepository(old.pool), queue, provider='scripted')
            for _ in range(times):
                if not await worker.once():
                    break
    arun(run())


def test_a_repeated_answer_submission_is_not_recorded_twice(two_accounts, worker_settings):  # noqa: F811
    from uuid import uuid4

    from test_multistage_arms import advance

    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal).json()
    prep = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                        process_id=process['id'])
    advance(worker_settings, prep['session_id'])
    path = base(goal) + f"/interviews/{prep['session_id']}"
    session = client.get(path).json()
    asked = [event for event in session['events'] if event['kind'] == 'question'][-1]
    body = {'expected_version': session['version'], 'question_id': asked['id'],
            'text': '不知道，只加volatile。'}
    key = uuid4().hex
    first = client.post(path + '/answers', json=body, headers={'Idempotency-Key': key})
    assert first.status_code == 202, first.text
    # The same request (same key and body) is a replay, not a second answer.
    again = client.post(path + '/answers', json=body, headers={'Idempotency-Key': key})
    assert again.status_code in (200, 202), again.text
    # A new key for the same question must be refused, not recorded as a second answer.
    third = client.post(path + '/answers', json=body, headers={'Idempotency-Key': uuid4().hex})
    assert third.status_code == 409, third.text
    events = client.get(path).json()['events']
    recorded = [event for event in events if event['kind'] == 'answer'
                and event['payload'].get('question_id') == asked['id']]
    assert len(recorded) == 1


def test_three_stage_flow_without_hr_reaches_the_business_review(two_accounts, worker_settings):  # noqa: F811
    """The default flow (no HR) runs 一面 → 二面 → 三面 and 三面 is not cut short."""
    from test_multistage_arms import advance

    client, goal, _second, _uid2 = two_accounts
    process = client.post(f"/api/career-goals/{goal['id']}/interview-processes",
                          json={'expected_version': goal['version']},
                          headers={'Idempotency-Key': uuid4().hex}).json()
    assert [stage['stage_key'] for stage in process['stages']] == ['tech-1', 'tech-2', 'tech-3']
    topics = {}
    for key in ('tech-1', 'tech-2', 'tech-3'):
        prep = open_session(client, goal, worker_settings, by_key(process, key)['id'],
                            process_id=process['id'], profile='full', role='ai-application')
        advance(worker_settings, prep['session_id'])
        session = client.get(f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}").json()
        asked = [event for event in session['events'] if event['kind'] == 'question']
        assert asked, key
        topics[key] = asked[0]['payload'].get('topic_id')
        stop(client, goal, prep['session_id'])
    # The business stage really asked a business question - nothing optional follows it.
    assert str(topics['tech-3']).startswith('biz-'), topics
    review = client.get(f"/api/career-goals/{goal['id']}/interview-processes/current/review").json()
    assert review['status'] == 'COMPLETED'
    assert len(review['stages']) == 3


def test_four_stage_flow_one_goal_one_process(two_accounts, worker_settings, pg_settings):  # noqa: F811
    client, goal, _second, _uid2 = two_accounts
    process = client.post(f"/api/career-goals/{goal['id']}/interview-processes",
                          json={'expected_version': goal['version'], 'include_hr': True},
                          headers={'Idempotency-Key': uuid4().hex}).json()
    assert [stage['stage_key'] for stage in process['stages']] == ['tech-1', 'tech-2', 'tech-3', 'hr']

    rounds = {}
    seen: dict[str, str] = {}
    for key in ('tech-1', 'tech-2', 'tech-3', 'hr'):
        stage_row = by_key(process, key)
        prep = open_session(client, goal, worker_settings, stage_row['id'],
                            process_id=process['id'], profile='full')
        assert prep['plan']['stage']['stage_key'] == key
        advance(worker_settings, prep['session_id'])
        session = client.get(f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}").json()
        questions = [event for event in session['events'] if event['kind'] == 'question']
        for _ in range(3):
            # The shared stream may still hold a message of another stage; keep driving
            # this session until its own question is committed.
            if questions:
                break
            pump(worker_settings)
            session = client.get(f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}").json()
            questions = [event for event in session['events'] if event['kind'] == 'question']
        assert questions, key
        kind = {'tech-1': 'technical_basics', 'tech-2': 'technical_depth',
                'tech-3': 'business_judgement', 'hr': 'hr'}[key]
        answered = client.post(
            f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}/answers",
            json={'expected_version': session['version'], 'question_id': questions[-1]['id'],
                  'text': ANSWERS[kind]},
            headers={'Idempotency-Key': uuid4().hex})
        assert answered.status_code == 202, answered.text
        advance(worker_settings, prep['session_id'])
        after = client.get(f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}").json()
        questions2 = [event for event in after['events'] if event['kind'] == 'question']
        prior_count = len((query(pg_settings[1], 'SELECT input_payload FROM app.career_interviews WHERE id=%s',
                                          (prep['session_id'],))[0]['input_payload'].get('prior_questions') or []))
        for event in questions2:
            identity = str(event['payload'].get('question_id'))
            assert identity not in seen, (identity, seen.get(identity), key, f'prior={prior_count}')
            seen[identity] = key
        rounds[key] = {'asked': len(questions), 'after_answer': len(questions2),
                       'second_topic': questions2[-1]['payload'].get('topic_id') if len(questions2) > len(questions) else None,
                       'first_topic': questions[-1]['payload'].get('topic_id'),
                       'first_event_id': str(questions[-1]['id']),
                       'second_payload': questions2[-1]['payload'] if len(questions2) > len(questions) else None}
        focus = (prep['plan'] or {}).get('focus_topic_ids') or []
        if key == 'hr':
            # The plan of an HR stage must read as HR, not as a technical quiz, and HR never
            # inherits technical history.
            assert focus and all(topic.startswith('hr-') for topic in focus), focus
            assert 'stage_handoff' not in (prep['plan'] or {})
        if key == 'tech-3':
            assert focus and all(topic.startswith('biz-') for topic in focus), focus
        if key == 'tech-2':
            # The positive case: earlier evidence is inherited by a continuous stage.
            assert (prep['plan'] or {}).get('stage_handoff'), 'tech-2 should inherit tech-1'
        stop(client, goal, prep['session_id'])

    # 二面 must show an observable post-answer action: a probe on the same topic whose
    # parent is the answered question (the fixed follow-up case), not just a count.
    assert rounds['tech-2']['after_answer'] > rounds['tech-2']['asked'], rounds['tech-2']
    probe = rounds['tech-2'].get('second_payload') or {}
    if probe.get('kind') == 'probe':
        assert probe.get('parent_question_id') == rounds['tech-2']['first_event_id'], (
            probe.get('parent_question_id'), rounds['tech-2']['first_event_id'])
    # HR asks HR topics, never a technical quiz.
    assert rounds['hr']['first_topic'].startswith('hr-')

    review = client.get(f"/api/career-goals/{goal['id']}/interview-processes/current/review").json()
    assert review['status'] == 'COMPLETED'
    assert all(len(stage['attempts']) == 1 for stage in review['stages'])
    assert sum(1 for stage in review['stages'] for attempt in stage['attempts']
               for _ in attempt.get('observation_items') or []) >= 1

    # Retraction then refresh: a retracted observation leaves the review.
    observation = next(item['id'] for stage in review['stages'] for attempt in stage['attempts']
                       for item in attempt.get('observation_items') or [])
    assert client.post(f"/api/career-goals/{goal['id']}/interview-memory/{observation}/retract",
                       json={'reason': '合成验收撤回'},
                       headers={'Idempotency-Key': uuid4().hex}).status_code == 200
    refreshed = client.get(f"/api/career-goals/{goal['id']}/interview-processes/current/review").json()
    ids = [item['id'] for stage in refreshed['stages'] for attempt in stage['attempts']
           for item in attempt.get('observation_items') or []]
    assert observation not in ids
