"""F07Z-199: verified public fragments are stored once and reused without a new search."""
import json

import httpx
import pytest
from psycopg import AsyncConnection

from interview_agent.connectors.experience_providers import BAIDU_URL, SearchService
from interview_agent.connectors.interview_experiences import ExperienceLookup
from interview_agent.question_banks.public_sources import save, topic_key
from test_interview_prep_planning import run_mock_plan
from test_interview_prep_repository import checkpoints, context, pg_settings
from test_interview_repository import answer as submit_answer, question
from test_interview_wiki import goal_for, items, review, start
from test_postgres import arun, query
from test_question_banks import imported, selected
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


def test_cross_language_jd_reuses_published_wiki_and_selected_bank(
        context, worker_settings, pg_settings, tmp_path):
    client, _, uid = context
    owner = pg_settings[1]
    original = 'Evaluate retrieval quality using relevance labels.'
    jd = '岗位职责\n评估检索结果的相关性和召回率。'
    assert topic_key(original) != topic_key(jd.splitlines()[1].rstrip('。'))
    quote = '面试问了如何为检索评估构建相关性标注，并比较不同召回策略。'

    async def save_fragment():
        async with await AsyncConnection.connect(owner.conninfo()) as conn:
            assert await save(conn, uid, 'ai-application', [{
                'id': 'retrieval-sample', 'url': URL1, 'title': '本机协议样本', 'excerpt': quote,
                'content_sha256': 'a' * 64, 'catalog_id': 'mj-nc-2026-2550',
                'catalog_url': 'https://mianstack.com/interview/mj-nc-2026-2550',
                'read_url': 'https://mianstack.com/interview/mj-nc-2026-2550/?view=questions',
            }], target_quote=original) == 1

    arun(save_fragment())
    [source] = query(owner,
                     'SELECT id,catalog_id,catalog_url,read_url FROM app.interview_public_sources '
                     'WHERE user_id=%s', (uid,))
    assert source['catalog_id'] == 'mj-nc-2026-2550'
    assert source['catalog_url'] == 'https://mianstack.com/interview/mj-nc-2026-2550'
    assert source['read_url'].endswith('/?view=questions')
    wiki_text = '如何给检索候选做相关性标注，并比较两种召回策略？'
    created = client.post('/api/runtime/interview-wiki/drafts', json={
        'source_id': str(source['id']), 'title': '检索相关性评估', 'question': wiki_text, 'quote': quote,
    })
    assert created.status_code == 200, created.text
    draft = created.json()
    bank_text = 'Which metrics would you use to evaluate relevance in document retrieval?'
    bank = imported(client, {'schema_version': 1, 'name': 'Cross-language bank', 'items': [{
        'item_id': 'retrieval-evaluation', 'title': 'Retrieval quality evaluation',
        'question': bank_text, 'kind': 'short_answer', 'roles': ['ai-application'], 'reference': '',
    }]})

    def prepare_and_open():
        goal = goal_for(client, jd)
        plan = run_mock_plan(worker_settings, owner, client, goal, tmp_path,
                             json.dumps({'rationale': 'Fixed comparison'}), requests=[],
                             role='ai-application', profile='full', use_resume=False,
                             question_banks=selected(bank))
        assert plan['status'] == 'WAITING_FOR_USER', plan.get('error_code')
        return plan['plan'], question(start(client, worker_settings, goal, plan))['payload']

    pending, from_bank = prepare_and_open()
    assert from_bank['source'] == 'private_bank' and from_bank['text'] == bank_text
    assert 'wiki_question_count' not in pending

    assert review(client, draft, 'publish').status_code == 200
    published, from_wiki = prepare_and_open()
    assert set(published['jd_coverage'][0]['planned_sources']) == {'wiki', 'private_bank'}
    assert from_wiki['source'] == 'wiki_reused' and from_wiki['text'] == wiki_text
    assert from_wiki['wiki']['id'] == draft['id']
    assert from_wiki['experience_reference']['quote'] == quote

    assert review(client, draft, 'withdraw', draft['id']).status_code == 200
    withdrawn, back_to_bank = prepare_and_open()
    assert 'wiki_question_count' not in withdrawn
    assert back_to_bank['source'] == 'private_bank'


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


def test_mcp_frozen_evidence_compares_wire_and_preserves_actual_citation(
        context, worker_settings, pg_settings, tmp_path):
    from hashlib import sha256

    from interview_agent.career.repository import digest
    from interview_agent.interview_prep.frozen_evidence import envelope
    from interview_agent.question_banks.public_sources import frozen_version_current, save
    from test_interview_prep_planning import once
    from test_interview_prep_repository import confirm, view
    from test_interview_repository import process, view as session_view
    from test_postgres import arun
    from test_worker import resources

    client, _, user_id = context
    owner = pg_settings[1]
    anchor = JD.rstrip('。')
    target = {
        'id': 'experience-frozen-selected', 'title': '本地合成样本', 'url': URL1,
        'excerpt': USED + '后续核对范围包括输入记录、工具事件和执行结论。' * 10,
        'content_sha256': sha256(USED.encode()).hexdigest(), 'target_quote': anchor,
    }
    alternatives = [{**target, 'id': f'experience-frozen-{i}', 'url': f'https://www.nowcoder.com/discuss/{211000 + i}',
                     'excerpt': UNUSED + '额外的验证信息见这次整理的公开考察点。' * 11}
                    for i in range(3)]

    async def seed():
        async with resources(worker_settings) as (repo, _queue), repo.pool.connection() as conn:
            # Save the selected item last so both arms have the same first-ranked source.
            assert await save(conn, user_id, 'ai-application', [*alternatives, target]) == 4
            assert not await frozen_version_current(conn, '00000000-0000-0000-0000-000000000001',
                                                    'ai-application', envelope(target))

    arun(seed())
    text = '\n'.join(['岗位职责', JD, *(f'{i}. 负责协调产品需求、讨论交付时间并向各方沟通项目进度。'
                                       for i in range(1, 24))])
    answer = {'generated_questions': [{
        'title': 'Agent 轨迹故障归因', 'question': '怎样从轨迹定位 Agent 工具选择错误和执行失败？',
        'target_quote': anchor, 'experience_id': target['id'], 'experience_quote': USED,
    }]}
    results = {}
    for arm in ('inline', 'mcp'):
        goal = goal_for(client, text)
        bodies, sizes = [], []
        prep = run_mock_plan(worker_settings, owner, client, goal, tmp_path,
                             json.dumps(answer, ensure_ascii=False), requests=bodies, request_sizes=sizes,
                             frozen_evidence_id=target['id'] if arm == 'mcp' else None,
                             role='ai-application', profile='full', use_resume=False)
        assert prep['status'] == 'WAITING_FOR_USER', prep.get('error_code')
        assert prep['plan'].get('experience_question_count') == 1, prep['plan']
        session = start(client, worker_settings, goal, prep)
        event = question(session)
        evidence = event['payload']['experience_reference']
        assert evidence['url'] == URL1 and evidence['quote'] == USED
        if arm == 'mcp':
            assert evidence['frozen_excerpt_sha256'] == digest(target['excerpt'])
            messages = [json.loads(m['content']) for m in bodies[-1]['messages'] if m['role'] == 'tool']
            assert messages[-1]['source']['id'] == target['id']
            assert all('excerpt' not in entry for entry in messages[0]['frozen_evidence'])
        stopped = client.post(f"/api/career-goals/{goal['id']}/interviews/{session['id']}/stop",
                              json={'expected_version': session['version']})
        assert stopped.status_code == 200, stopped.text
        [reference] = stopped.json()['report']['experience_references']
        assert reference['question_event_ids'] == [event['id']]
        results[arm] = {'HTTP': len(sizes), 'sizes': sizes, 'peak': max(sizes), 'total': sum(sizes),
                        'delivered': prep['plan']['experience_source_read_count']}
    assert results['mcp']['HTTP'] == 3 and results['inline']['HTTP'] == 2
    assert results['mcp']['delivered'] == 1

    goal = goal_for(client, text)
    prepared = run_mock_plan(worker_settings, owner, client, goal, tmp_path,
                             json.dumps(answer, ensure_ascii=False), requests=[], frozen_evidence_id=target['id'],
                             role='ai-application', profile='full', use_resume=False)
    assert prepared['plan']['experience_question_count'] == 1
    assert confirm(client, goal, prepared).status_code == 200
    assert arun(once(worker_settings))
    opened = view(client, goal, prepared['id'])
    assert opened['status'] == 'SUCCEEDED'
    query(owner, 'UPDATE app.interview_public_sources SET withdrawn_at=clock_timestamp() '
                 'WHERE user_id=%s AND source_id=%s RETURNING id', (user_id, target['id']))
    arun(process(worker_settings))
    stale = session_view(client, goal, {'id': opened['session_id']})
    assert stale['status'] == 'STALE' and stale['run']['error_code'] == 'experience_source_changed'
    assert not any(event['kind'] == 'question' for event in stale['events'])
    print(json.dumps(results, ensure_ascii=False, sort_keys=True))


def test_mianstack_provenance_survives_preparation_delivery_and_withdrawal(
        context, worker_settings, pg_settings, tmp_path):
    """One synthetic catalog hit flows through preparation, storage, delivery and review."""
    from interview_agent.connectors.interview_experiences import (
        MIANSTACK_CATALOG_URL, MianstackCatalog,
    )

    client, _, uid = context
    owner = pg_settings[1]
    catalog_id = 'mj-nc-2026-2550'
    detail = f'https://mianstack.com/interview/{catalog_id}'
    read_url = detail + '/?view=questions'
    calls = []

    def catalog_page():
        quotes = ''.join(f'<blockquote><p>{text}</p></blockquote>'
                         for text in ('简单介绍一下你的项目。', USED))
        outside = '面试官还问：负责 Agent 评测时如何定位故障阶段？'
        return (f'<html><body><blockquote><p>{outside}</p></blockquote>'
                f'<div class="timeline-content">{quotes}</div>'
                f'<footer><a href="{URL1}">原帖</a></footer></body></html>')

    def provider(request):
        calls.append(str(request.url))
        path = str(request.url).split('?')[0].rstrip('/')
        if path == MIANSTACK_CATALOG_URL:
            assert '评测' in request.url.params['q']
            assert request.url.params['job'] == 'ai-app'
            assert request.url.params['page'] == '1'
            return httpx.Response(200, json={'items': [{
                'id': catalog_id, 'url': read_url, 'heading': '合成 AI 评测面经',
                'metadata': {'job': 'ai-app'}, 'questionCount': 2, 'snippet': '评测故障归因',
            }]})
        if path == detail:
            assert request.url.params['view'] == 'questions'
            return httpx.Response(200, text=catalog_page(),
                                  headers={'Content-Type': 'text/html; charset=utf-8'})
        raise AssertionError(f'unexpected request {request.url}')

    goal = goal_for(client, JD)
    lookup = ExperienceLookup(lambda: True, '', transport=httpx.MockTransport(provider),
                              catalog=MianstackCatalog(), semantic_passages=True)
    prepared = run_mock_plan(worker_settings, owner, client, goal, tmp_path,
                             planner(USED), requests=[], experience_lookup=lookup,
                             role='ai-application', profile='full', use_resume=False)
    assert prepared['status'] == 'WAITING_FOR_USER', prepared.get('error_code')
    assert prepared['plan']['experience_question_count'] == 1
    assert len(calls) == 2

    [stored_source] = query(
        owner,
        'SELECT id,source_id,url,excerpt,catalog_id,catalog_url,read_url '
        'FROM app.interview_public_sources WHERE user_id=%s AND withdrawn_at IS NULL', (uid,))
    assert stored_source['source_id'].startswith('experience-')
    assert stored_source['url'] == URL1
    assert stored_source['excerpt'] == USED
    assert stored_source['catalog_id'] == catalog_id
    assert stored_source['catalog_url'] == detail
    assert stored_source['read_url'] == read_url

    session = start(client, worker_settings, goal, prepared)
    event = question(session)
    reference = event['payload']['experience_reference']
    assert event['payload']['source'] == 'public_experience'
    assert reference['url'] == URL1 and reference['quote'] == USED
    assert reference['catalog_id'] == catalog_id
    assert reference['catalog_url'] == detail and reference['read_url'] == read_url

    answer_text = '我会把工具选择、参数生成和执行返回分开记录，再用同一批样例回放。'
    answered = submit_answer(client, goal, session, answer_text)
    assert answered.status_code == 202, answered.text
    answered_session = answered.json()
    assert next(event for event in answered_session['events']
                if event['kind'] == 'answer')['payload']['text'] == answer_text

    stopped = client.post(f"/api/career-goals/{goal['id']}/interviews/{session['id']}/stop",
                          json={'expected_version': answered_session['version']})
    assert stopped.status_code == 200, stopped.text
    [reported] = stopped.json()['report']['experience_references']
    assert stopped.json()['report']['questions'] == 1
    assert reported['url'] == URL1 and reported['quote'] == USED
    assert reported['catalog_id'] == catalog_id
    assert reported['catalog_url'] == detail and reported['read_url'] == read_url
    assert reported['origin'] == 'public_experience'
    assert reported['question_event_ids'] == [event['id']]

    withdrawn = client.post(
        f"/api/question-banks/public-sources/{stored_source['id']}/withdraw", json={})
    assert withdrawn.status_code == 200 and withdrawn.json()['withdrawn'] is True
    assert query(owner, 'SELECT id FROM app.interview_public_sources '
                        'WHERE user_id=%s AND withdrawn_at IS NULL', (uid,)) == []
    next_goal = goal_for(client, JD)
    plain = run_mock_plan(worker_settings, owner, client, next_goal, tmp_path,
                          plain_planner(), requests=[], experience_lookup=None,
                          role='ai-application', profile='full', use_resume=False)
    assert plain['status'] == 'WAITING_FOR_USER', plain.get('error_code')
    assert plain['plan'].get('experience_question_count', 0) == 0
    assert 'public_experience' not in plain['plan']['jd_coverage'][0]['planned_sources']
