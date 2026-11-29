from uuid import uuid4

import pytest

from interview_agent.interviews.context import scope_view
from test_experience_import import PREVIEWS, confirm as commit_source, request_for
from test_interview_prep_repository import (
    arun, base, checkpoints, confirm, create, interviews, once, pg_settings, post, query,
    view as preparation_view, worker_settings,
)
from test_interview_repository import answer, process, question, view as session_view
from test_material_repository import material_context
from test_postgres import client_for, signup


pytestmark = [pytest.mark.postgres, pytest.mark.redis]
SOURCE = '面试官问了如何验证 Java SQL 并发事务？'
OTHER = '如何判断潮湿环境下葡萄种植的灌溉时间？'


def save(client, text, consent=None, key=None):
    body = {'source_text': text}
    if consent is not None:
        body['use_for_training'] = consent
    result = post(client, PREVIEWS, body, key)
    assert result.status_code == 201, result.text
    return result.json()


@pytest.mark.parametrize('prepared', (True, False))
def test_ordinary_training_reuses_saved_experience_without_a_new_bank(
    material_context, checkpoints, worker_settings, pg_settings, prepared,
):
    client, goal = material_context
    base_path = base(goal)
    old = save(client, '如何处理 Java SQL 并发下的数据更新？')
    saved = save(client, SOURCE + '\n' + OTHER, True)
    duplicate = save(client, SOURCE + '\n' + OTHER, True)
    assert old['use_for_training'] is False and saved['use_for_training'] is True
    with client_for(pg_settings[0]) as other:
        other.headers['Origin'] = pg_settings[0].origin
        signup(other)
        save(other, '怎样验证 Java SQL 高并发下的事务隔离？', True)
    assert all(bank['origin'] == 'builtin' for bank in client.get('/api/question-banks').json()['banks'])
    if prepared:
        created = create(client, goal, profile='full', use_resume=False)
        assert created.status_code == 202
        arun(once(worker_settings))
        ready = preparation_view(client, goal, created.json()['id'])
        assert ready['status'] == 'WAITING_FOR_USER'
        candidates = ready['plan']['saved_experience_candidates']
        assert len(candidates) == 1 and candidates[0]['title'] == '如何验证 Java SQL 并发事务？'
        assert 'experience_selection' not in ready['plan']
        assert confirm(client, goal, ready).json()['status'] == 'PENDING'
        arun(once(worker_settings))
        opened = preparation_view(client, goal, ready['id'])
        assert opened['status'] == 'SUCCEEDED', opened
        sid = opened['session_id']
    else:
        created = post(client, base_path + '/interviews', {
            'expected_version': 1, 'role': 'java-backend', 'profile': 'full', 'use_resume': False,
        })
        assert created.status_code == 202, created.text
        sid = created.json()['id']
    arun(process(worker_settings))
    session = session_view(client, goal, {'id': sid})
    event = question(session)
    assert event['payload']['source'] == 'saved_experience'
    assert event['payload']['saved_experience']['preview_id'] == duplicate['preview_id']
    assert event['payload']['has_reference'] is False
    assert answer(client, goal, session, '构造两个事务在同一记录上的冲突。').status_code == 202
    scope = query(pg_settings[1],
                  'SELECT input_payload FROM app.career_interview_runs WHERE session_id=%s ORDER BY session_version DESC LIMIT 1',
                  (sid,))[0]['input_payload']
    assert SOURCE not in str(scope_view(scope))
    arun(process(worker_settings))
    updated = session_view(client, goal, session)
    assert post(client, base_path + f'/interviews/{sid}/stop',
                {'expected_version': updated['version']}).status_code == 200
    report = session_view(client, goal, session)['report']['saved_experience']
    assert report['candidate_count'] == 1
    assert [entry['quote'] for entry in report['questions']] == [SOURCE]


def test_source_withdrawal_stales_frozen_plan_and_cannot_be_revived_by_reupload(
    material_context, checkpoints, worker_settings, pg_settings,
):
    client, goal = material_context
    key = uuid4().hex
    saved = save(client, SOURCE, True, key)
    assert post(client, PREVIEWS, {'source_text': SOURCE}, key).json() == {'code': 'idempotency_conflict'}
    created = create(client, goal, profile='full', use_resume=False).json()
    arun(once(worker_settings))
    ready = preparation_view(client, goal, created['id'])
    assert ready['plan']['saved_experience_candidates']
    path = f"{PREVIEWS}/{saved['preview_id']}/training"
    with client_for(pg_settings[0]) as other:
        other.headers['Origin'] = pg_settings[0].origin
        signup(other)
        assert other.patch(path, json={'enabled': False}).status_code == 404
    assert client.patch(path, json={'enabled': False}).json()['use_for_training'] is False
    assert confirm(client, goal, ready).json()['error_code'] == 'experience_source_changed'
    assert not interviews(pg_settings[1], goal['id'])
    assert save(client, SOURCE, True)['use_for_training'] is False
    listed = client.get(PREVIEWS).json()['items']
    assert len(listed) == 1 and listed[0]['use_for_training'] is False
    refreshed = create(client, goal, profile='full', use_resume=False).json()
    arun(once(worker_settings))
    assert 'saved_experience_candidates' not in preparation_view(client, goal, refreshed['id'])['plan']


def test_confirmed_exclusions_and_disabled_bank_do_not_fall_back_to_saved_raw(
    material_context, checkpoints, worker_settings,
):
    client, goal = material_context
    saved = save(client, SOURCE + '\n' + OTHER, True)
    choice = request_for(saved)
    choice['role'] = 'java-backend'
    choice['questions'] = choice['questions'][:1]
    choice['questions'][0]['question'] = '如何验证 Java SQL 并发事务的回滚边界？'
    receipt = commit_source(client, saved, choice).json()
    created = create(client, goal, profile='full', use_resume=False).json()
    arun(once(worker_settings))
    ready = preparation_view(client, goal, created['id'])
    assert len(ready['plan']['saved_experience_candidates']) == 1
    assert '回滚边界' in ready['plan']['saved_experience_candidates'][0]['title']
    assert client.patch('/api/question-banks/' + receipt['banks'][0]['bank_id'],
                        json={'expected_revision': 1, 'enabled': False}).status_code == 200
    assert confirm(client, goal, ready).json()['error_code'] == 'experience_source_changed'
    retry = create(client, goal, profile='full', use_resume=False).json()
    arun(once(worker_settings))
    assert 'saved_experience_candidates' not in preparation_view(client, goal, retry['id'])['plan']
