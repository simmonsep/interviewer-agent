"""F07Z-200: 'only this experience' freezes the selected material as the whole technical scope."""
import pytest

from test_experience_import import confirm as commit_source, preview, request_for
from test_interview_prep_repository import (checkpoints, confirm, context, create, once, view)
from test_interview_repository import answer, process, question, view as session_view
from test_interview_wiki import goal_for, start
from test_postgres import arun, pg_settings
from test_worker import worker_settings


pytestmark = [pytest.mark.postgres, pytest.mark.redis]
JD = '负责 Agent 评测并定位故障阶段。'


def test_only_scope_skips_generated_and_role_pack_supplements(
        context, worker_settings, pg_settings):
    client, _, _uid = context
    saved = preview(client, 2)
    receipt = commit_source(client, saved, request_for(saved)).json()
    goal = goal_for(client, JD)
    created = create(client, goal, role='ai-application', profile='full', use_resume=False,
                     experience_import_id=receipt['import_id'], experience_scope='only')
    assert created.status_code == 202, created.text
    arun(once(worker_settings))
    ready = view(client, goal, created.json()['id'])
    assert ready['status'] == 'WAITING_FOR_USER', ready.get('error_code')
    assert ready['experience_scope'] == 'only'
    assert ready['experience_selected_questions'] == 2
    assert ready['plan'].get('generated_question_count', 0) == 0
    assert 'generated_questions' not in ready['plan']

    started = start(client, worker_settings, goal, ready)
    first = question(started)
    assert first['payload']['source'] == 'private_bank'
    assert first['payload']['imported_experience']
    assert first['payload']['topic_id'].startswith('b-')
    session = session_view(client, goal, started)
    for _ in range(4):
        if session['status'] == 'COMPLETED':
            break
        assert answer(client, goal, session, '先用可重复的评测集复现，再按 trace 分段验证。').status_code == 202
        arun(process(worker_settings))
        session = session_view(client, goal, started)
    assert session['status'] == 'COMPLETED'
    assert session['report']['imported_experience']['questions']
    assert len(session['report']['imported_experience']['questions']) == 2
    from test_postgres import query
    scope = query(pg_settings[1],
                  'SELECT input_payload FROM app.career_interview_runs WHERE session_id=%s '
                  'ORDER BY session_version DESC LIMIT 1', (started['id'],))[0]['input_payload']
    assert len(scope['pack']['topics']) == 2
    assert all(identity.startswith('b-') for identity in scope['pack']['topics'])


def test_only_scope_without_a_source_is_rejected(context):
    client, _, _uid = context
    goal = goal_for(client, JD)
    response = create(client, goal, role='ai-application', profile='full', use_resume=False,
                      experience_scope='only')
    assert response.status_code in (400, 422)
    assert response.json()['code'] == 'invalid_request'
