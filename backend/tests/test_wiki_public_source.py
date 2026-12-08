"""Public-source Wiki drafts from manual curation or actual interview questions."""
import json

import pytest
from psycopg import AsyncConnection

from interview_agent.question_banks.public_sources import save
from test_interview_prep_planning import FakePlanner, once, plan_of, run_mock_plan
from test_interview_prep_repository import checkpoints, context, create, post, view
from test_interview_repository import question, view as session_view
from test_interview_wiki import WIKI, goal_for, items, prepare, review, start
from test_postgres import arun, client_for, pg_settings, query, signup
from test_worker import worker_settings


pytestmark = [pytest.mark.postgres, pytest.mark.redis]
JD = '负责 Agent 评测并定位故障阶段。'
QUOTE = '这一轮要求我结合日志分别定位工具选择、参数生成与外部执行三个阶段的问题。'
URL = 'https://www.nowcoder.com/discuss/310001'


def add_source(uid, owner, app_settings, *, jd=JD, quote=QUOTE, url=URL, role='ai-application'):
    async def run():
        async with await AsyncConnection.connect(app_settings.database.conninfo()) as conn:
            return await save(conn, uid, role, [{
                'id': 'experience-public-1', 'title': '合成公开面经', 'url': url,
                'excerpt': quote, 'content_sha256': 'a' * 64,
                'fetched_at': '2026-11-27T00:00:00+00:00',
            }], target_quote=jd)
    arun(run())
    return str(query(owner, 'SELECT id FROM app.interview_public_sources WHERE user_id=%s AND url=%s',
                     (uid,url))[0]['id'])


def test_general_requirement_wiki_reuses_its_exact_anchor_and_stays_out_of_only_scope(
        context, worker_settings, pg_settings):
    from test_experience_import import confirm as commit_source, preview, request_for

    client, _, uid = context
    jd = '量化向量索引的召回损失并比较 HNSW 与精确近邻'
    quote = '面试官问：怎样用精确近邻作为基线评估 HNSW 索引的实际漏召回？'
    source_id = add_source(uid, pg_settings[1], pg_settings[0], jd=jd, quote=quote)
    result = client.post(WIKI + '/drafts', json={'source_id': source_id, 'title': '向量召回损失',
                                               'question': quote.removeprefix('面试官问：'), 'quote': quote})
    assert result.status_code == 200, result.text
    draft = result.json()
    assert draft['topic_key'].startswith('requirement-')
    assert review(client, draft, 'publish').status_code == 200

    other_requirement = '要求了解 CI 回归用例'
    goal = goal_for(client, f'{jd}；{other_requirement}。')
    planned = prepare(client, worker_settings, goal, FakePlanner(result=plan_of()))
    assert planned['plan']['wiki_question_count'] == 1
    assert 'wiki' in planned['plan']['jd_coverage'][0]['planned_sources']
    assert 'wiki' not in planned['plan']['jd_coverage'][1]['planned_sources']
    session = start(client, worker_settings, goal, planned)
    assert question(session)['payload']['wiki']['id'] == draft['id']

    saved = preview(client, 2)
    receipt = commit_source(client, saved, request_for(saved)).json()
    only_goal = goal_for(client, jd)
    created = create(client, only_goal, role='ai-application', profile='full', use_resume=False,
                     experience_import_id=receipt['import_id'], experience_scope='only')
    assert created.status_code == 202, created.text
    assert arun(once(worker_settings))
    strict_plan = view(client, only_goal, created.json()['id'])
    assert 'wiki_question_count' not in strict_plan['plan']
    only_session = start(client, worker_settings, only_goal, strict_plan)
    assert question(only_session)['payload']['source'] == 'private_bank'


def test_asked_public_question_creates_one_reviewable_draft_for_its_role(
        context, worker_settings, pg_settings, tmp_path):
    client, _, uid = context
    anchor = '负责 PostgreSQL 的锁等待诊断'
    excerpt = '面试官问：怎样从等待事件找出最长阻塞链的根事务？'
    original = '如何利用 PostgreSQL 等待事件定位阻塞链的根事务？'
    rewritten = '线上连接大量等待时，你会怎样找到最先持锁的事务？'
    role = 'java-backend'
    source_id = add_source(uid, pg_settings[1], pg_settings[0], jd=anchor, quote=excerpt, role=role)

    def new_goal():
        response = post(client, '/api/career-goals/', {
            'message': '按岗位练习', 'jd_text': anchor, 'conditions': {'direction': 'Java 后端'},
        })
        assert response.status_code == 202, response.text
        return response.json()

    def with_source(goal, wording):
        def model(requests):
            scope = next(json.loads(message['content']) for message in requests[-1]['messages']
                         if message['role'] == 'tool')
            [fragment] = scope['interview_experiences']['sources']
            return json.dumps({'generated_questions': [{
                'title': '锁等待诊断', 'question': wording,
                'target_quote': anchor, 'experience_id': fragment['id'], 'experience_quote': excerpt,
            }]}, ensure_ascii=False)

        plan = run_mock_plan(worker_settings, pg_settings[1], client, goal, tmp_path, model,
                             requests=[], role=role, profile='full', use_resume=False)
        assert plan['status'] == 'WAITING_FOR_USER', plan.get('error_code')
        assert plan['plan']['experience_question_count'] == 1
        return plan

    first = new_goal()
    prepared = with_source(first, original)
    assert items(client) == []
    event = question(start(client, worker_settings, first, prepared))
    assert event['payload']['source'] == 'public_experience'
    [draft] = items(client)
    assert draft['status'] == 'pending' and draft['topic_key'].startswith('requirement-')
    assert draft['source_event_id'] == event['id'] and draft['source_public_id'] == source_id
    assert draft['document']['experience_reference']['quote'] == excerpt

    duplicate_goal = new_goal()
    duplicate = with_source(duplicate_goal, rewritten)
    assert not duplicate['plan'].get('wiki_question_count')
    assert question(start(client, worker_settings, duplicate_goal, duplicate))['payload']['text'] == rewritten
    assert items(client) == [draft]
    manual = client.post(WIKI + '/drafts', json={
        'source_id': source_id, 'title': '另一次整理', 'question': rewritten, 'quote': excerpt,
    })
    assert manual.status_code == 200 and manual.json()['id'] == draft['id']

    assert review(client, draft, 'publish').status_code == 200
    unrelated_role = prepare(client, worker_settings, goal_for(client, anchor), FakePlanner(result=plan_of()))
    assert not unrelated_role['plan'].get('wiki_question_count')

    def fresh_java_plan(goal):
        response = create(client, goal, role=role, profile='full', use_resume=False)
        assert response.status_code == 202, response.text
        assert arun(once(worker_settings))
        prepared = view(client, goal, response.json()['id'])
        assert prepared['status'] == 'WAITING_FOR_USER', prepared.get('error_code')
        return prepared

    next_goal = new_goal()
    next_plan = fresh_java_plan(next_goal)
    assert next_plan['plan']['wiki_question_count'] == 1
    reused = question(start(client, worker_settings, next_goal, next_plan))['payload']
    assert reused['source'] == 'wiki_reused' and reused['wiki']['id'] == draft['id']
    assert reused['text'] == original
    assert [item['id'] for item in items(client)] == [draft['id']]

    assert client.post(f'/api/question-banks/public-sources/{source_id}/withdraw', json={}).status_code == 200
    assert not fresh_java_plan(new_goal())['plan'].get('wiki_question_count')
    assert review(client, draft, 'publish').json()['code'] == 'wiki_source_withdrawn'


def test_unused_preparation_evidence_can_be_reviewed_and_reused_in_a_later_session(
        context, worker_settings, pg_settings, tmp_path):
    client, _, uid = context
    anchor = '为有副作用的 Agent 工具设计安全重试'
    excerpt = '面试官追问：外部工具超时但已写入时，如何核对操作状态再判断是否重试？'
    ordinary = '设计工具重试预算时，你会如何限制单个任务的最大执行时间？'
    suggested = '工具超时且写入结果未知时，你会查哪些回执，再决定是否重试？'
    source_id = add_source(uid, pg_settings[1], pg_settings[0], jd=anchor, quote=excerpt)

    def planned(goal, quote):
        def model(requests):
            scope = next(json.loads(message['content']) for message in requests[-1]['messages']
                         if message['role'] == 'tool')
            [fragment] = scope['interview_experiences']['sources']
            return json.dumps({
                'generated_questions': [{'title': '工具重试预算', 'question': ordinary, 'target_quote': anchor}],
                'wiki_suggestion': {'title': '写入结果未知的重试', 'question': suggested, 'target_quote': anchor,
                                    'experience_id': fragment['id'], 'experience_quote': quote},
            }, ensure_ascii=False)

        requests = []
        result = run_mock_plan(worker_settings, pg_settings[1], client, goal, tmp_path, model,
                               requests=requests, role='ai-application', profile='full', use_resume=False)
        assert len(requests) == 2
        assert result['status'] == 'WAITING_FOR_USER', result.get('error_code')
        assert result['plan']['generated_question_count'] == 1
        assert result['plan']['experience_question_count'] == 0
        assert 'wiki_suggestion' not in result['plan'] and suggested not in str(result['plan'])
        return result

    bad = planned(goal_for(client, anchor), '面经里根本没有写的仿造引用，应该被拒绝。')
    assert 'wiki_draft_count' not in bad['plan'] and items(client) == []

    goal = goal_for(client, anchor)
    original = planned(goal, excerpt)
    assert original['plan']['wiki_draft_count'] == 1
    [draft] = items(client)
    assert draft['status'] == 'pending' and draft['source_public_id'] == source_id
    assert draft.get('source_event_id') is None
    assert draft['document']['question'] == suggested
    assert draft['document']['experience_reference']['quote'] == excerpt
    asked = question(start(client, worker_settings, goal, original))['payload']
    assert asked['source'] == 'jd_generated' and asked['text'] == ordinary

    repeat = planned(goal_for(client, anchor), excerpt)
    assert 'wiki_draft_count' not in repeat['plan'] and items(client) == [draft]
    assert review(client, draft, 'publish').status_code == 200
    next_goal = goal_for(client, anchor)
    next_plan = prepare(client, worker_settings, next_goal, FakePlanner(result=plan_of()))
    reused = question(start(client, worker_settings, next_goal, next_plan))['payload']
    assert reused['source'] == 'wiki_reused' and reused['wiki']['id'] == draft['id']
    assert reused['text'] == suggested


@pytest.mark.parametrize('ending', ['user_stop', 'deadline', 'worker_finish', 'source_withdrawn'])
def test_unasked_sourced_candidate_is_retained_when_the_session_ends(
        context, worker_settings, pg_settings, tmp_path, ending):
    client, _, uid = context
    first_anchor = '设计并行调用多个外部 API 的工作流'
    second_anchor = '处理工具调用超时后的状态核对与安全重试'
    excerpt = '面试官问：工具请求超时以后，如何先核对上次执行结果再决定是否重试？'
    opening_text = '并行请求中只有一路超时，怎样保留其他结果并独立处理超时？'
    unasked_text = '外部工具已经收到请求却返回超时，你会怎样核对状态并决定是否重试？'
    source_id = add_source(uid, pg_settings[1], pg_settings[0], jd=second_anchor, quote=excerpt)

    def model(requests):
        scope = next(json.loads(message['content']) for message in requests[-1]['messages']
                     if message['role'] == 'tool')
        [fragment] = scope['interview_experiences']['sources']
        return json.dumps({'generated_questions': [
            {'title': '并行请求降级', 'question': opening_text, 'target_quote': first_anchor},
            {'title': '状态未知的重试', 'question': unasked_text, 'target_quote': second_anchor,
             'experience_id': fragment['id'], 'experience_quote': excerpt},
        ]}, ensure_ascii=False)

    goal = goal_for(client, f'岗位职责：\n{first_anchor}。\n{second_anchor}。')
    prepared = run_mock_plan(worker_settings, pg_settings[1], client, goal, tmp_path, model,
                             requests=[], role='ai-application', profile='full', use_resume=False)
    assert prepared['status'] == 'WAITING_FOR_USER', prepared.get('error_code')
    assert prepared['plan']['experience_question_count'] == 1
    session = start(client, worker_settings, goal, prepared)
    assert question(session)['payload']['text'] == opening_text
    assert items(client) == []

    if ending == 'worker_finish':
        from interview_agent.interviews.repository import InterviewRepository
        from test_interview_repository import answer, notification
        from test_worker import resources

        query(pg_settings[1], "UPDATE app.career_interviews SET deadline_at=clock_timestamp()+interval '120 seconds' "
              "WHERE id=%s RETURNING id", (session['id'],))
        assert answer(client, goal, session, '对每条调用单独设置超时，归一化失败后汇总其余结果。').status_code == 202
        message = notification(pg_settings[1], session['id'])

        async def finish():
            async with resources(worker_settings) as (old, _queue):
                repository = InterviewRepository(old.pool)
                claim = await repository.claim(message)
                assert claim is not None
                assert await repository.save(claim, {'action': 'finish', 'summary': '本轮已结束。'}, 'scripted_protocol')
                assert await repository.complete(claim)

        arun(finish())
        finished = session_view(client, goal, session)
        assert finished['report']['stop_reason'] == 'agent_finished'
    elif ending == 'deadline':
        query(pg_settings[1], "UPDATE app.career_interviews SET deadline_at=clock_timestamp()-interval '1 second' "
              "WHERE id=%s RETURNING id", (session['id'],))
        finished = session_view(client, goal, session)
    else:
        if ending == 'source_withdrawn':
            assert client.post(f'/api/question-banks/public-sources/{source_id}/withdraw', json={}).status_code == 200
        response = client.post(f"/api/career-goals/{goal['id']}/interviews/{session['id']}/stop",
                               json={'expected_version': session['version']})
        assert response.status_code == 200, response.text
        finished = response.json()
    assert finished['status'] == 'COMPLETED'
    assert finished['report']['questions'] == 1
    assert 'experience_references' not in finished['report']
    if ending == 'source_withdrawn':
        assert items(client) == []
        return
    [draft] = items(client)
    assert draft['status'] == 'pending' and draft['source_public_id'] == source_id
    assert draft.get('source_event_id') is None
    assert draft['document']['question'] == unasked_text
    assert draft['document']['experience_reference']['quote'] == excerpt

    path = f"/api/career-goals/{goal['id']}/interviews/{session['id']}"
    assert client.post(path + '/stop', json={'expected_version': finished['version']}).status_code == 200
    assert session_view(client, goal, session)['report']['questions'] == 1
    assert items(client) == [draft]
    if ending == 'user_stop':
        assert review(client, draft, 'publish').status_code == 200
        next_goal = goal_for(client, second_anchor)
        next_plan = prepare(client, worker_settings, next_goal, FakePlanner(result=plan_of()))
        asked = question(start(client, worker_settings, next_goal, next_plan))['payload']
        assert asked['source'] == 'wiki_reused' and asked['wiki']['id'] == draft['id']


def test_withdrawn_pending_source_cannot_replace_active_wiki(context, pg_settings):
    client, _, uid = context
    first = add_source(uid, pg_settings[1], pg_settings[0])
    second_quote = '面试官要求我用失败样例区分参数错误和外部服务错误。'
    second = add_source(uid, pg_settings[1], pg_settings[0], quote=second_quote,
                        url='https://www.nowcoder.com/discuss/310002')

    def draft(source, quote):
        response = client.post(WIKI + '/drafts', json={'source_id': source, 'title': '分阶段排查',
                                                     'question': '你会怎样区分失败阶段？', 'quote': quote})
        assert response.status_code == 200, response.text
        return response.json()

    active = draft(first, QUOTE)
    pending = draft(second, second_quote)
    assert review(client, active, 'publish').status_code == 200
    assert client.post(f'/api/question-banks/public-sources/{second}/withdraw', json={}).status_code == 200
    rejected = review(client, pending, 'publish', expected=active['id'])
    assert rejected.status_code == 409 and rejected.json()['code'] == 'wiki_source_withdrawn'
    states = {item['id']: item['status'] for item in client.get(WIKI).json()['items']}
    assert states == {active['id']: 'active', pending['id']: 'pending'}


def test_public_source_can_be_curated_reused_and_withdrawn(
        context, worker_settings, pg_settings):
    client, _, uid = context
    source_id = add_source(uid, pg_settings[1], pg_settings[0])
    body = {'source_id': source_id, 'title': '评测失败的分阶段定位',
            'question': '你会怎样结合日志区分工具选择、参数生成和外部执行三个阶段？',
            'probe': '如果日志缺少工具入参，你先补哪一项？', 'kind': 'scenario',
            'difficulty': 'intermediate', 'quote': QUOTE}
    first = client.post(WIKI + '/drafts', json=body)
    assert first.status_code == 200, first.text
    draft = first.json()
    assert draft['status'] == 'pending' and draft.get('source_event_id') is None
    assert draft['source_kind'] == 'public_source'
    duplicate = client.post(WIKI + '/drafts', json=body)
    assert duplicate.status_code == 200
    assert duplicate.json()['id'] == draft['id'] and duplicate.json()['version'] == draft['version']

    assert client.post(WIKI + f"/{draft['id']}/review",
                       json={'action': 'publish', 'expected_active_id': None}).status_code == 200
    # Simulate a fresh API process: a new app instance reads the same database and session.
    with client_for(pg_settings[0]) as fresh:
        fresh.headers['Origin'] = pg_settings[0].origin
        fresh.cookies.update(client.cookies)
        goal = goal_for(fresh, JD)
        ready = prepare(fresh, worker_settings, goal, FakePlanner(result=plan_of()))
        assert ready['plan']['wiki_question_count'] == 1
        session = start(fresh, worker_settings, goal, ready)
        asked = question(session)['payload']
        assert asked['source'] == 'wiki_reused' and asked['wiki']['id'] == draft['id']
        stopped = fresh.post(f"/api/career-goals/{goal['id']}/interviews/{session['id']}/stop",
                             json={'expected_version': session['version']})
        assert stopped.status_code == 200
        assert stopped.json()['report']['wiki_questions'] == 1
        [reference] = stopped.json()['report']['experience_references']
        assert reference['origin'] == 'wiki_reused' and reference['wiki']['id'] == draft['id']
        assert reference['question_event_ids'] == [question(session)['id']]

    response = client.post(f'/api/question-banks/public-sources/{source_id}/withdraw', json={})
    assert response.status_code == 200
    assert response.json()['withdrawn'] is True
    assert client.get('/api/question-banks/public-sources').json()['items'] == []
    second = goal_for(client, JD)
    no_wiki = prepare(client, worker_settings, second, FakePlanner(result=plan_of()))
    assert 'wiki_question_count' not in no_wiki['plan']


def test_another_account_cannot_curate_the_fragment(context, pg_settings):
    client, _, uid = context
    source_id = add_source(uid, pg_settings[1], pg_settings[0])
    from test_postgres import client_for
    with client_for(pg_settings[0]) as other:
        other.headers['Origin'] = pg_settings[0].origin
        signup(other)
        response = other.post(WIKI + '/drafts', json={
            'source_id': source_id, 'title': '别人的资料', 'question': '不应成功',
            'quote': QUOTE})
        assert response.status_code == 404
