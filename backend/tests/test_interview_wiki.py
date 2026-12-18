"""Persist real question events, review versions, and reuse on an independent preparation."""
import json

import httpx
import pytest

from interview_agent.connectors.public_reference import CATALOG, PreparationReference
from test_interview_prep_planning import FakePlanner, once, plan_of, run_mock_plan
from test_interview_prep_repository import base, checkpoints, confirm, context, create, view
from test_interview_repository import answer, process, question, view as session_view
from test_postgres import arun, client_for, pg_settings, query, signup
from test_preparation_reference import MARKDOWN, PASSAGE, TOPIC
from test_worker import worker_settings

pytestmark = [pytest.mark.postgres, pytest.mark.redis]
WIKI = '/api/runtime/interview-wiki'
JD = '使用 LangGraph 实现中断恢复，需要处理写入副作用。'
QUESTION = '中断前已经把请求写入存储，恢复时如何避免重复写入？'


def goal_for(client, jd=JD):
    from test_interview_prep_repository import post
    response = post(client, '/api/career-goals/', {
        'message': '按岗位做一次完整面试', 'jd_text': jd,
        'conditions': {'direction': 'AI 应用开发'},
    })
    assert response.status_code == 202, response.text
    return response.json()


def with_source(client, owner, settings, goal, tmp_path, wording=QUESTION):
    lookup = PreparationReference(lambda: True, transport=httpx.MockTransport(
        lambda request: httpx.Response(200, text=MARKDOWN)))
    plan = {'generated_questions': [{
        'title': '中断恢复时的重复执行',
        'question': wording, 'probe': '哪一步适合检查幂等键？',
        'target_quote': '中断恢复', 'source_id': TOPIC, 'source_quote': PASSAGE,
    }]}
    result = run_mock_plan(settings, owner, client, goal, tmp_path,
                           json.dumps(plan), requests=[], reference_lookup=lookup,
                           role='ai-application', profile='full', use_resume=False)
    assert result['status'] == 'WAITING_FOR_USER', result['error_code']
    assert result['plan']['public_reference_count'] == 1
    return result


def start(client, settings, goal, plan):
    response = confirm(client, goal, plan)
    assert response.status_code == 200, response.text
    assert arun(once(settings))
    started = view(client, goal, plan['id'])
    assert started['status'] == 'SUCCEEDED', started.get('error_code')
    arun(process(settings))
    return session_view(client, goal, {'id': started['session_id']})


def review(client, item, action, expected=None):
    return client.post(WIKI + f"/{item['id']}/review",
                       json={'action': action, 'expected_active_id': expected})


def prepare(client, settings, goal, planner):
    response = create(client, goal, role='ai-application', profile='full', use_resume=False)
    assert response.status_code == 202, response.text
    assert arun(once(settings, lambda claim: planner))
    return view(client, goal, response.json()['id'])


def items(client):
    response = client.get(WIKI)
    assert response.status_code == 200, response.text
    return response.json()['items']


def test_real_question_event_becomes_private_wiki_and_is_reused_without_planner(
        context, worker_settings, pg_settings, tmp_path):
    client, _, _user = context
    goal = goal_for(client)
    first_plan = with_source(client, pg_settings[1], worker_settings, goal, tmp_path)
    assert items(client) == []
    original = start(client, worker_settings, goal, first_plan)
    original_question = question(original)
    assert original_question['payload']['text'] == QUESTION
    [draft] = items(client)
    assert draft['status'] == 'pending' and draft['source_event_id'] == original_question['id']
    assert draft['document']['public_reference']['quote'] == PASSAGE
    assert 'target_quote' not in draft['document']
    pre_publish = FakePlanner(result=plan_of())
    pending_plan = prepare(client, worker_settings, goal_for(client), pre_publish)
    assert pre_publish.calls == 1 and 'wiki_question_count' not in pending_plan['plan']

    with client_for(pg_settings[0]) as other:
        other.headers['Origin'] = pg_settings[0].origin
        assert other.get(WIKI).status_code == 401
        other_user = signup(other)['user']['id']
        try:
            assert items(other) == []
            assert review(other, draft, 'publish').status_code == 404
            other_plan = FakePlanner(result=plan_of())
            prepare(other, worker_settings, goal_for(other), other_plan)
            assert other_plan.calls == 1
        finally:
            query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (other_user,))

    assert review(client, draft, 'publish').json()['status'] == 'active'
    assert review(client, draft, 'publish').json()['status'] == 'active'
    changed_goal = goal_for(client, '面向 LangGraph 的人工确认和中断恢复。')
    unused_planner = FakePlanner(result=plan_of())
    reuse = prepare(client, worker_settings, changed_goal, unused_planner)
    assert not unused_planner.calls
    assert reuse['plan']['planner'] == 'wiki-reuse'
    assert reuse['plan']['wiki_question_count'] == 1 and reuse['plan']['generated_question_count'] == 0
    assert QUESTION not in str(reuse)
    session = start(client, worker_settings, changed_goal, reuse)
    asked = question(session)['payload']
    assert asked['source'] == 'wiki_reused' and asked['wiki']['id'] == draft['id']
    assert asked['text'] == QUESTION and asked['has_reference'] is False
    assert [item['id'] for item in items(client)] == [draft['id']]
    # Drain to the terminal state instead of assuming exactly ten answer/worker turns:
    # a turn may need more than one worker pass, and the closing round is not an answer.
    answered = set()
    for _ in range(24):
        session = session_view(client, changed_goal, session)
        if session['status'] in ('COMPLETED', 'STOPPED', 'FAILED'):
            break
        asked = question(session)
        if asked['id'] not in answered:
            answered.add(asked['id'])
            submitted = answer(client, changed_goal, session, '我会核对检查点和写入记录，验证恢复后的最终状态。')
            assert submitted.status_code == 202, submitted.text
        arun(process(worker_settings))
    session = session_view(client, changed_goal, session)
    assert session['status'] == 'COMPLETED', session['run']
    # The full profile runs to its 12-question ceiling; the old fixed loop of ten
    # answer/worker pairs could never reach the terminal state.
    assert session['report']['questions'] == 12
    assert session['report']['wiki_questions'] == 2
    assert session['report']['generated_questions'] == 0
    [reference] = session['report']['public_references']
    assert reference['quote'] == PASSAGE
    assert reference['origin'] == 'wiki_reused'
    assert reference['wiki'] == {'id': draft['id'], 'version': draft['version'], 'topic_key': TOPIC}
    assert reference['question_event_ids'] == [event['id'] for event in session['events']
                                               if event['payload'].get('source') == 'wiki_reused']


@pytest.mark.parametrize('check_other_official_topic', [False, True])
def test_one_wiki_hit_does_not_repeat_its_lookup_or_skip_other_requirements(
        context, worker_settings, pg_settings, tmp_path, check_other_official_topic):
    from test_interview_prep_repository import post

    client, _, _user = context
    seed = goal_for(client)
    owner = pg_settings[1]
    start(client, worker_settings, seed, with_source(client, owner, worker_settings, seed, tmp_path))
    [draft] = items(client)
    assert review(client, draft, 'publish').status_code == 200

    if check_other_official_topic:
        source_id = 'langchain-streaming'
        passage = 'You can choose from `updates` (agent progress) and messages for model tokens.'
        extra = '怎样区分页面上的工具进度事件和模型逐字输出？'
        extra_requirement = '用 LangChain 流式输出传达进度'
        citation = {'source_id': source_id, 'source_quote': passage}
    else:
        extra = '怎样用精确近邻结果作为基线判断向量索引是否漏召回？'
        extra_requirement = '量化向量索引召回损失'
        citation = {}
    goal = goal_for(client, 'LangGraph 中断恢复；' + extra_requirement + '。')
    requests = []
    doc_requests = []

    def fetch(request):
        doc_requests.append(str(request.url))
        return httpx.Response(200, text='# Streaming\n\n' + passage if check_other_official_topic else MARKDOWN)

    lookup = PreparationReference(lambda: True, transport=httpx.MockTransport(fetch))
    plan = run_mock_plan(worker_settings, owner, client, goal, tmp_path,
                         json.dumps({'generated_questions': [{
                             'title': extra_requirement, 'target_quote': extra_requirement,
                             'target_requirement_id': 'r2', 'question': extra, **citation,
                         }], **({'official_reference_decision': 'use'} if citation else {})}),
                         requests=requests, reference_lookup=lookup,
                         role='ai-application', profile='full', use_resume=False)
    assert plan['status'] == 'WAITING_FOR_USER', plan['error_code']
    assert len(requests) == 2
    assert plan['plan']['wiki_question_count'] == plan['plan']['generated_question_count'] == 1
    assert 'wiki' in plan['plan']['jd_coverage'][0]['planned_sources']
    assert plan['plan']['jd_coverage'][1]['planned_sources'] == ['jd_generated']
    assert all(t['function']['name'] != 'lookup_official_reference' for t in requests[0]['tools'])
    scope = next(json.loads(m['content']) for m in requests[1]['messages'] if m['role'] == 'tool')
    if check_other_official_topic:
        assert doc_requests == [CATALOG[source_id].url]
        assert scope['official_reference']['target_requirement_id'] == 'r2'
        assert plan['plan']['public_reference_count'] == 1
    else:
        assert doc_requests == [] and 'official_reference' not in scope
        assert plan['plan']['public_reference_status'] == 'not_requested'
    session = start(client, worker_settings, goal, plan)
    asked = question(session)['payload']
    assert asked['source'] == 'wiki_reused' and asked['wiki']['id'] == draft['id']
    for _ in range(3):
        if any(event['kind'] == 'question' and event['payload']['text'] == extra for event in session['events']):
            break
        assert answer(client, goal, session, '我会核对题目里的条件，再验证两种路径。').status_code == 202
        arun(process(worker_settings))
        session = session_view(client, goal, session)
    else:
        pytest.fail('the requirement-specific generated question was not asked')
    ended = post(client, base(goal) + f"/interviews/{session['id']}/stop",
                 {'expected_version': session['version']}).json()
    references = {entry['id']: entry['quote'] for entry in ended['report']['public_references']}
    assert references == ({TOPIC: PASSAGE, source_id: passage} if check_other_official_topic else {TOPIC: PASSAGE})
    assert ended['report']['public_references'][0]['origin'] == 'wiki_reused'
    if check_other_official_topic:
        fresh = ended['report']['public_references'][1]
        assert fresh['origin'] == 'current_preparation' and 'wiki' not in fresh
        assert fresh['question_event_ids'] == [event['id'] for event in ended['events']
                                               if event['kind'] == 'question' and event['payload']['text'] == extra]


def test_two_wiki_topics_skip_their_lookups_and_both_versions_guard_the_session(
        context, worker_settings, pg_settings, tmp_path):
    from test_interview_prep_repository import post

    client, _, _user = context
    owner = pg_settings[1]
    streaming = 'langchain-streaming'
    middleware = 'langchain-middleware'
    sources = {
        TOPIC: ('用 LangGraph 中断恢复处理审批', '中断恢复', QUESTION),
        streaming: ('用 LangChain 流式输出传达状态', '流式输出', '如何区分工具进度和模型内容？'),
        middleware: ('用 LangChain 中间件统一工具校验', '中间件', '怎样在调用前判断工具是不是可用？'),
    }
    versions = {}
    quotations = {}
    for topic, (jd, anchor, wording) in sources.items():
        passage = f'The documentation describes {CATALOG[topic].locator} in this workflow.'
        quotations[topic] = passage
        seed = goal_for(client, jd)
        lookup = PreparationReference(lambda: True, transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text='# Docs\n\n'+passage)))
        plan = run_mock_plan(worker_settings, owner, client, seed, tmp_path,
            json.dumps({'official_reference_decision': 'use', 'generated_questions': [{
                'title': anchor, 'target_quote': anchor, 'question': wording,
                'source_id': topic, 'source_quote': passage,
            }]}), requests=[], reference_lookup=lookup, role='ai-application', profile='full', use_resume=False)
        assert plan['plan']['public_reference_count'] == 1
        start(client, worker_settings, seed, plan)
        version = next(item for item in items(client) if item['topic_key'] == topic)
        assert review(client, version, 'publish').json()['status'] == 'active'
        versions[topic] = version

    missing = 'langchain-structured-output'
    jd = ('岗位职责：'+sources[TOPIC][0]+'；'+sources[streaming][0]
          +'\n加分项：'+sources[middleware][0]+'；用 LangChain 结构化输出约束结果')
    goal = goal_for(client, jd)
    lookups = []

    def fetch(request):
        lookups.append(str(request.url))
        return httpx.Response(200, text='# Docs\n\nThe documentation explains '
                             +CATALOG[missing].locator+' in this workflow.')

    prepared = run_mock_plan(worker_settings, owner, client, goal, tmp_path,
                             json.dumps({'generated_questions': []}), requests=[],
                             reference_lookup=PreparationReference(lambda: True, transport=httpx.MockTransport(fetch)),
                             role='ai-application', profile='full', use_resume=False)
    assert lookups == [CATALOG[missing].url]
    assert prepared['plan']['wiki_question_count'] == 2
    assert ['wiki' in row['planned_sources'] for row in prepared['plan']['jd_coverage']] == [True, True, False, False]
    session = start(client, worker_settings, goal, prepared)
    asked = [question(session)['payload']['wiki']['id']]
    assert answer(client, goal, session, '我会把每条状态和触发条件记录下来。').status_code == 202
    arun(process(worker_settings))
    session = session_view(client, goal, session)
    asked.append(question(session)['payload']['wiki']['id'])
    assert asked == [versions[TOPIC]['id'], versions[streaming]['id']]
    completed = post(client, base(goal)+f"/interviews/{session['id']}/stop",
                     {'expected_version': session['version']}).json()
    assert completed['report']['wiki_questions'] == 2
    assert {item['id']: item['quote'] for item in completed['report']['public_references']} == {
        TOPIC: quotations[TOPIC], streaming: quotations[streaming],
    }

    only_two = sources[TOPIC][0]+'；'+sources[streaming][0]
    pending_goal = goal_for(client, only_two)
    unused_planner = FakePlanner(result=plan_of())
    pending = prepare(client, worker_settings, pending_goal, unused_planner)
    assert unused_planner.calls == 0 and pending['plan']['planner'] == 'wiki-reuse'
    running_goal = goal_for(client, only_two)
    running = start(client, worker_settings, running_goal,
                    prepare(client, worker_settings, running_goal, FakePlanner(result=plan_of())))
    second = versions[streaming]
    assert review(client, second, 'withdraw', second['id']).json()['status'] == 'withdrawn'
    assert view(client, pending_goal, pending['id'])['error_code'] == 'wiki_source_withdrawn'
    stale = session_view(client, running_goal, running)
    assert stale['status'] == 'STALE' and stale['report']['stop_reason'] == 'wiki_source_withdrawn'
    assert question(stale) == question(running)
    refreshed = prepare(client, worker_settings, goal_for(client, only_two), FakePlanner(result=plan_of()))
    assert refreshed['plan']['wiki_question_count'] == 1


def test_versions_deduplicate_and_withdraw_prepared_or_open_sessions(
        context, worker_settings, pg_settings, tmp_path):
    client, _, _user = context
    owner = pg_settings[1]
    for wording in (QUESTION, QUESTION, '外部审批恢复后，怎样核对数据库里的执行记录？'):
        goal = goal_for(client)
        start(client, worker_settings, goal,
              with_source(client, owner, worker_settings, goal, tmp_path, wording))
    new, old = items(client)
    assert [new['version'], old['version']] == [2, 1]
    assert review(client, old, 'publish').json()['status'] == 'active'
    assert review(client, new, 'publish').json()['code'] == 'wiki_version_conflict'
    assert review(client, new, 'publish', old['id']).json()['status'] == 'active'
    assert review(client, old, 'restore', new['id']).json()['status'] == 'active'
    assert items(client)[0]['status'] == 'archived'

    pending_goal = goal_for(client)
    waiting = prepare(client, worker_settings, pending_goal, FakePlanner(result=plan_of()))
    opened_goal = goal_for(client)
    plan = prepare(client, worker_settings, opened_goal, FakePlanner(result=plan_of()))
    opened = start(client, worker_settings, opened_goal, plan)
    asked = question(opened)
    assert review(client, old, 'withdraw', old['id']).json()['status'] == 'withdrawn'
    assert view(client, pending_goal, waiting['id'])['error_code'] == 'wiki_source_withdrawn'
    history = session_view(client, opened_goal, opened)
    assert history['status'] == 'STALE' and history['report']['stop_reason'] == 'wiki_source_withdrawn'
    assert question(history) == asked
    no_reuse = FakePlanner(result=plan_of())
    replaced = prepare(client, worker_settings, goal_for(client), no_reuse)
    assert no_reuse.calls == 1 and 'wiki_question_count' not in replaced['plan']
    assert review(client, old, 'restore').json()['code'] == 'wiki_version_not_reviewable'
