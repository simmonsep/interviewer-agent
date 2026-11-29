"""F07Z-199: verified public fragments are stored once and reused without a new search."""
import json

import httpx
import pytest

from interview_agent.connectors.experience_providers import BAIDU_URL, SearchService
from interview_agent.connectors.interview_experiences import ExperienceLookup
from test_interview_prep_planning import run_mock_plan
from test_interview_prep_repository import checkpoints, context, pg_settings
from test_interview_repository import question
from test_interview_wiki import goal_for, items, review, start
from test_postgres import query
from test_worker import worker_settings


pytestmark = [pytest.mark.postgres, pytest.mark.redis]
JD = '负责 Agent 评测并定位故障阶段。'
USED = '面试官追问：如何从记录中区分评测失败是工具选择错误还是执行错误？'
UNUSED = '面经还提到另一个细节：失败定位要分别检查工具参数、执行超时和外部服务返回。'
URL1 = 'https://www.nowcoder.com/discuss/210001'
URL2 = 'https://www.nowcoder.com/discuss/210002'


def body(text):
    return f'<html><body><article><p>{text}</p></article></body></html>'


def search(request):
    if str(request.url).split('?')[0] == BAIDU_URL:
        return httpx.Response(200, json={'references': [
            {'title': '合成公开面经 A', 'url': URL1},
            {'title': '合成公开面经 B', 'url': URL2},
        ]})
    if str(request.url) == URL1:
        return httpx.Response(200, text=body(USED), headers={'Content-Type': 'text/html'})
    if str(request.url) == URL2:
        return httpx.Response(200, text=body(UNUSED), headers={'Content-Type': 'text/html'})
    raise AssertionError(f'unexpected search request: {request.url}')


def planner(marker):
    def model(requests):
        value = next(json.loads(message['content']) for message in requests[-1]['messages']
                     if message['role'] == 'tool')
        experiences = value.get('interview_experiences') or {}
        source = next(item for item in experiences.get('sources') or []
                      if marker in item.get('excerpt', ''))
        return json.dumps({'generated_questions': [{
            'title': '从公开面经定位评测失败',
            'question': f'如果按公开面经的做法，{marker[:22]}，你会怎样验证？',
            'target_quote': source.get('target_quote') or experiences['target_quote'],
            'experience_id': source['id'],
            'experience_quote': marker,
        }]}, ensure_ascii=False)
    return model


def plain_planner():
    def model(requests):
        value = next(json.loads(message['content']) for message in requests[-1]['messages']
                     if message['role'] == 'tool')
        quote = next(row['quote'] for row in value.get('jd_requirements') or []
                     if len(row['quote']) <= 120)
        return json.dumps({'generated_questions': [{
            'title': '普通岗位题', 'question': '请说明你会如何验证这个岗位要求。',
            'target_quote': quote,
        }]}, ensure_ascii=False)
    return model


def stored(uid, owner):
    return query(owner,
                 'SELECT source_id,url,excerpt,target_quote FROM app.interview_public_sources '
                 'WHERE user_id=%s AND withdrawn_at IS NULL ORDER BY url', (uid,))


def test_public_fragments_are_reused_without_a_second_search_and_withdraw_cleanly(
        context, worker_settings, pg_settings, tmp_path):
    client, _, uid = context
    first = goal_for(client, JD)
    lookup = ExperienceLookup(lambda: True, 'mock-key', service=SearchService('baidu', BAIDU_URL),
                              transport=httpx.MockTransport(search), semantic_passages=True)
    plan = run_mock_plan(worker_settings, pg_settings[1], client, first, tmp_path,
                         planner(USED), requests=[], experience_lookup=lookup,
                         role='ai-application', profile='full', use_resume=False)
    assert plan['status'] == 'WAITING_FOR_USER', plan.get('error_code')
    assert plan['plan']['experience_question_count'] == 1
    assert 'public_experience' in plan['plan']['jd_coverage'][0]['planned_sources']
    assert len(stored(uid, pg_settings[1])) == 2

    session = start(client, worker_settings, first, plan)
    event = question(session)
    assert event['payload']['source'] == 'public_experience'
    assert event['payload']['text'].startswith('如果按公开面经的做法')

    second = goal_for(client, JD)
    calls = []

    def forbidden(request):
        calls.append(str(request.url))
        raise AssertionError('a saved public fragment should not trigger a search')

    reused = ExperienceLookup(lambda: False, 'unused-key',
                              service=SearchService('baidu', BAIDU_URL),
                              transport=httpx.MockTransport(forbidden), semantic_passages=True)
    plan2 = run_mock_plan(worker_settings, pg_settings[1], client, second, tmp_path,
                          planner(UNUSED), requests=[], experience_lookup=reused,
                          role='ai-application', profile='full', use_resume=False)
    assert plan2['status'] == 'WAITING_FOR_USER', plan2.get('error_code')
    assert plan2['plan']['experience_question_count'] == 1
    assert plan2['plan']['experience_search_status'] == 'stored'
    assert plan2['plan']['stored_public_source_count'] == 2
    assert plan2['plan']['experience_source_read_count'] == 2
    assert plan2['plan']['experience_search_required'] is False
    assert calls == []
    session2 = start(client, worker_settings, second, plan2)
    event2 = question(session2)
    assert event2['payload']['source'] == 'public_experience'
    assert event2['payload']['experience_reference']['url'] == URL2
    assert len(stored(uid, pg_settings[1])) == 2
    stopped = client.post(f"/api/career-goals/{second['id']}/interviews/{session2['id']}/stop",
                          json={'expected_version': session2['version']})
    assert stopped.status_code == 200, stopped.text
    [reference] = stopped.json()['report']['experience_references']
    assert reference['url'] == URL2
    assert reference['origin'] == 'public_experience' and 'wiki' not in reference
    assert reference['question_event_ids'] == [event2['id']]

    event_draft = next(item for item in items(client) if item['source_event_id'] == event['id'])
    assert review(client, event_draft, 'publish').status_code == 200

    # Withdrawing the account's saved fragments makes the next preparation fall back to the
    # ordinary sources; no old excerpt is returned.
    query(pg_settings[1], 'UPDATE app.interview_public_sources SET withdrawn_at=clock_timestamp() '
                          'WHERE user_id=%s AND withdrawn_at IS NULL RETURNING id', (uid,))
    assert stored(uid, pg_settings[1]) == []
    third = goal_for(client, JD)
    plan3 = run_mock_plan(worker_settings, pg_settings[1], client, third, tmp_path,
                          plain_planner(), requests=[], experience_lookup=None,
                          role='ai-application', profile='full', use_resume=False)
    assert plan3['status'] == 'WAITING_FOR_USER', plan3.get('error_code')
    assert plan3['plan'].get('experience_question_count', 0) == 0
    assert 'public_experience' not in plan3['plan']['jd_coverage'][0]['planned_sources']
    assert 'wiki_question_count' not in plan3['plan']
    assert review(client, event_draft, 'publish').json()['code'] == 'wiki_source_withdrawn'


def test_repeated_preparation_only_searches_eligible_uncovered_requirements(
        context, worker_settings, pg_settings, tmp_path):
    client, _, _ = context
    service = SearchService('baidu', BAIDU_URL)
    lookup = ExperienceLookup(lambda: True, 'mock-key', service=service,
                              transport=httpx.MockTransport(search), semantic_passages=True)
    seed = run_mock_plan(worker_settings, pg_settings[1], client, goal_for(client, JD), tmp_path,
                         planner(USED), requests=[], experience_lookup=lookup,
                         role='ai-application', profile='full', use_resume=False)
    assert seed['status'] == 'WAITING_FOR_USER', seed.get('error_code')
    queries = []

    def capture(request):
        assert str(request.url).split('?')[0] == BAIDU_URL
        queries.append(json.loads(request.content)['messages'][0]['content'])
        return httpx.Response(200, json={'references': []})

    def prepare_again(jd):
        reader = ExperienceLookup(lambda: True, 'mock-key', service=service,
                                  transport=httpx.MockTransport(capture), semantic_passages=True)
        result = run_mock_plan(worker_settings, pg_settings[1], client, goal_for(client, jd), tmp_path,
                               planner(UNUSED), requests=[], experience_lookup=reader,
                               role='ai-application', profile='full', use_resume=False)
        assert result['status'] == 'WAITING_FOR_USER', result.get('error_code')
        assert result['plan']['experience_question_count'] == 1
        return result['plan']

    repeated_jd = JD + '与产品团队协调工作进度。熟悉大模型评测。'
    assert prepare_again(repeated_jd)['experience_search_required'] is False
    assert queries == []

    wider_jd = repeated_jd + '熟悉 LangGraph 编排。'
    assert prepare_again(wider_jd)['experience_search_required'] is True
    assert queries == ['AI Agent LangGraph 面经']
