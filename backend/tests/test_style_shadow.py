"""Node 4 phase A: `on` really hits with a resume, `off` adds nothing to the payload."""
from pathlib import Path
from uuid import uuid4

import pytest

from test_multistage_arms import advance
from test_postgres import arun, client_for, pg_settings, query, signup  # noqa: F401
from test_worker import worker_settings  # noqa: F401

pytestmark = [pytest.mark.postgres, pytest.mark.redis]
GOAL = {'message': '准备Java后端面试', 'conditions': {'direction': 'Java后端'}}
ROOT = Path(__file__).resolve().parents[2]


def payload_of(settings, session_id):
    return query(settings[1], 'SELECT input_payload FROM app.career_interviews WHERE id=%s',
                 (session_id,))[0]['input_payload']


def stop(client, goal, session):
    version = client.get(f"/api/career-goals/{goal['id']}/interviews/{session}").json()['version']
    return client.post(f"/api/career-goals/{goal['id']}/interviews/{session}/stop",
                       json={'expected_version': version},
                       headers={'Idempotency-Key': uuid4().hex})


def open_interview(client, goal, draft_id=None):
    version = client.get(f"/api/career-goals/{goal['id']}").json()['version']
    created = client.post(f"/api/career-goals/{goal['id']}/interviews",
                          json={'expected_version': version, 'role': 'ai-application',
                                'max_questions': 2,
                                **({'draft_id': draft_id} if draft_id else {})},
                          headers={'Idempotency-Key': uuid4().hex})
    assert created.status_code in (200, 201, 202), created.text
    return created.json()['id']


def test_on_hits_with_a_resume_and_off_adds_nothing(pg_settings, worker_settings):  # noqa: F811
    from test_material_repository import process as material_process
    from test_material_repository import source, start, view as material_view

    off = pg_settings[0]
    on = off.model_copy(update={
        'style_profile_mode': 'on',
        'style_profile_path': str(ROOT / 'fixtures/style-profile/ai-application-intern-first.json')})
    # One app at a time: two open apps share global runtime state.
    with client_for(off) as client:
        client.headers['Origin'] = off.origin
        uid = signup(client)['user']['id']
        goal = client.post('/api/career-goals/', json=GOAL,
                           headers={'Idempotency-Key': uuid4().hex}).json()
        assert source(client, goal).status_code == 201
        assert start(client, goal, 1, mode='draft', draft_style='rewrite').status_code == 202
        arun(material_process(worker_settings))
        cookie = client.cookies.get(off.cookie_name)
        drafts = material_view(client, goal)['drafts']
        assert drafts, 'a draft is required'
        off_session = open_interview(client, goal, drafts[0]['id'])
        advance(worker_settings, off_session)
        off_payload = payload_of(pg_settings, off_session)
        assert 'style_profile' not in off_payload
        assert stop(client, goal, off_session).status_code == 200

    with client_for(on) as shadow:
        shadow.headers['Origin'] = on.origin
        shadow.cookies.set(on.cookie_name, cookie)
        on_session = open_interview(shadow, goal, drafts[0]['id'])
        advance(worker_settings, on_session)
        on_payload = payload_of(pg_settings, on_session)
        # Same controlled input in both arms: only the switch (and the stage state) differs.
        for key in ('pack', 'facts', 'target', 'policy', 'draft_id'):
            assert on_payload.get(key) == off_payload.get(key), key
        block = on_payload['style_profile']
        assert block['mode'] == 'on'
        assert block['fallback'] is None, block
        assert block['carrier'] == 'resume', block
        assert len(block['hints']) >= 1 and len(block['templates']) >= 1, block
        from interview_agent.interviews.context import compile_interview_context
        view = compile_interview_context({**payload_of(pg_settings, on_session),
                                          'question_history': [], 'current_question': None,
                                          'answer': None, 'assisted_topics': []})
        assert view['style_profile']['hints'], view.get('style_profile')
        assert stop(shadow, goal, on_session).status_code == 200
    query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (uid,))
