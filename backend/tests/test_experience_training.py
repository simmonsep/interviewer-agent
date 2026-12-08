from uuid import uuid4

import pytest

from interview_agent.interviews.context import scope_view
from test_experience_import import PREVIEWS, confirm as commit_source, request_for
from test_interview_prep_repository import (
    arun, base, checkpoints, confirm, create, interviews, once, pg_settings, post,
    query, view as preparation_view, worker_settings,
)
from test_interview_repository import answer, process, question, view as session_view
from test_material_repository import material_context, process as draft_worker, source, start, view as material_view


pytestmark = [pytest.mark.postgres, pytest.mark.redis]


def import_experience(client, raw, role='java-backend'):
    created = post(client, PREVIEWS, {'source_text': raw})
    assert created.status_code == 201, created.text
    preview = created.json()
    committed = commit_source(client, preview, {**request_for(preview), 'role': role})
    assert committed.status_code == 201, committed.text
    return committed.json()


@pytest.mark.parametrize('use_resume', (False, True))
def test_imported_source_prepares_opens_and_reports_only_published_questions(
    material_context, checkpoints, worker_settings, pg_settings, use_resume,
):
    client, goal = material_context
    draft = {}
    if use_resume:
        assert source(client, goal).status_code == 201
        assert start(client, goal, 1, mode='draft', draft_style='rewrite').status_code == 202
        arun(draft_worker(worker_settings))
        draft = {'draft_id': material_view(client, goal)['drafts'][0]['id']}
    raw = '独立原帖备注。\n面试官问了如何用 Java 验证 SQL 并发事务？\n如何处理 SQL 重复提交？'
    receipt = import_experience(client, raw)
    listed = client.get('/api/question-banks/experience-imports').json()['imports']
    assert len(listed) == 1 and listed[0]['import_id'] == receipt['import_id'] and listed[0]['question_count'] == 2
    response = create(client, goal, role=None, experience_import_id=receipt['import_id'],
                      profile='full', use_resume=use_resume, **draft)
    assert response.status_code == 202, response.text
    arun(once(worker_settings))
    ready = preparation_view(client, goal, response.json()['id'])
    assert ready['status'] == 'WAITING_FOR_USER'
    assert bool(ready['plan']['draft']) == use_resume
    assert ready['plan']['experience_selection']['selected_questions'] == 2
    assert not interviews(pg_settings[1], goal['id'])
    key = uuid4().hex
    assert confirm(client, goal, ready, key=key).json()['status'] == 'PENDING'
    arun(once(worker_settings))
    opened = preparation_view(client, goal, ready['id'])
    assert opened['status'] == 'SUCCEEDED', opened
    assert confirm(client, goal, ready, key=key).json()['session_id'] == opened['session_id']
    assert len(interviews(pg_settings[1], goal['id'])) == 1
    sid = opened['session_id']

    arun(process(worker_settings))
    session = session_view(client, goal, {'id': sid})
    if use_resume:
        assert question(session)['payload']['kind'] == 'project'
    for _ in range(5):
        event = question(session)
        if event['payload'].get('imported_experience'):
            break
        assert answer(client, goal, session, '我负责实现并验证两个事务竞争时的行为。').status_code == 202
        arun(process(worker_settings))
        session = session_view(client, goal, session)
    else:
        pytest.fail('no imported question was published')
    assert event['payload']['source'] == 'private_bank'
    assert event['payload']['has_reference'] is False
    assert event['payload']['imported_experience']['import_id'] == receipt['import_id']
    assert session['report'] is None
    assert answer(client, goal, session, '用两个连接交错执行并核对提交结果。').status_code == 202
    scope = query(pg_settings[1],
                  'SELECT input_payload FROM app.career_interview_runs WHERE session_id=%s ORDER BY session_version DESC LIMIT 1',
                  (sid,))[0]['input_payload']
    assert '面试官问了' not in str(scope_view(scope))
    arun(process(worker_settings))
    session = session_view(client, goal, session)
    assert post(client, base(goal) + f'/interviews/{sid}/stop', {'expected_version': session['version']}).status_code == 200
    report = session_view(client, goal, session)['report']['imported_experience']
    assert report['import_id'] == receipt['import_id']
    assert report['selected_questions'] == 2
    assert event['id'] in {item['question_event_id'] for item in report['questions']}
    for item in report['questions']:
        assert item['quote'] == raw[item['start']:item['end']]
    assert all(item['question_event_id'] in {entry['id'] for entry in session['events']}
               for item in report['questions'])


def test_preparation_uses_relevant_bank_group_and_stales_after_disable(
    material_context, checkpoints, worker_settings, pg_settings,
):
    client, goal = material_context
    lines = [f'怎样区分异地种植的情况 {index}？' for index in range(40)]
    raw = '\n'.join([*lines, '如何处理 Java SQL 事务并发？'])
    receipt = import_experience(client, raw)
    response = create(client, goal, role=None, profile='full', use_resume=False,
                      experience_import_id=receipt['import_id'])
    assert response.status_code == 202, response.text
    arun(once(worker_settings))
    ready = preparation_view(client, goal, response.json()['id'])
    selected = ready['plan']['experience_selection']
    assert selected['total_questions'] == 41 and selected['selected_questions'] == 21
    assert [bank['bank_id'] for bank in selected['banks']] == [receipt['banks'][index]['bank_id'] for index in (0, 2)]
    changed = client.patch('/api/question-banks/' + receipt['banks'][2]['bank_id'],
                           json={'expected_revision': 1, 'enabled': False})
    assert changed.status_code == 200
    result = confirm(client, goal, ready).json()
    assert result['status'] == 'STALE' and result['error_code'] == 'experience_source_changed'
    assert not interviews(pg_settings[1], goal['id'])
    for bank in receipt['banks'][:2]:
        assert client.patch('/api/question-banks/' + bank['bank_id'],
                            json={'expected_revision': 1, 'enabled': False}).status_code == 200
    unavailable = create(client, goal, role=None, profile='full', experience_import_id=receipt['import_id'])
    assert unavailable.status_code == 409 and unavailable.json()['code'] == 'experience_no_usable_banks'


def test_foreign_or_incompatible_import_does_not_create_preparation(material_context):
    client, goal = material_context
    receipt = import_experience(client, '如何验证工具重放？', role='ai-application')
    incompatible = create(client, goal, role=None, experience_import_id=receipt['import_id'])
    assert incompatible.status_code == 409 and incompatible.json()['code'] == 'experience_role_mismatch'
    unavailable = create(client, goal, role=None, experience_import_id=str(uuid4()))
    assert unavailable.status_code == 404
