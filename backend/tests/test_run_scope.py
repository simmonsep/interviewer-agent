"""Run isolation for the live-run export: per authorization, never per goal."""
import pytest
from uuid import uuid4

from test_postgres import client_for, pg_settings, query, signup  # noqa: F401  (fixtures)
from test_worker import worker_settings  # noqa: F401  (fixture)

pytestmark = [pytest.mark.postgres, pytest.mark.redis]
GOAL = {'message': '准备Java后端面试', 'conditions': {'direction': 'Java后端'}}


def create_goal(client):
    response = client.post('/api/career-goals/', json=GOAL,
                           headers={'Idempotency-Key': uuid4().hex})
    assert response.status_code in (200, 201, 202), response.text
    return response.json()


def open_interview(client, goal):
    version = client.get(f"/api/career-goals/{goal['id']}").json()['version']
    response = client.post(f"/api/career-goals/{goal['id']}/interviews",
                           json={'expected_version': version, 'role': 'java-backend',
                                 'max_questions': 2},
                           headers={'Idempotency-Key': uuid4().hex})
    assert response.status_code in (200, 201, 202), response.text
    body = response.json()
    return body['id'], body['run']['id']


def seed_call(pg_settings, authorization, operation):
    query(pg_settings[1], 'INSERT INTO app.model_authorizations(id,policy_hash,max_nano) '
                          'VALUES (%s,%s,%s) ON CONFLICT (id) DO NOTHING RETURNING id',
          (authorization, 'a' * 64, 100))
    query(pg_settings[1], '''INSERT INTO app.model_http_calls
        (id,authorization_id,operation_id,job_id,attempt,fencing_token,input_hash,payload_hash,
         payload_bytes,reserved_nano,purpose)
        VALUES (gen_random_uuid(),%s,%s,gen_random_uuid(),1,1,%s,%s,10,1,'career_interview')
        RETURNING id''', (authorization, operation, 'b' * 64, 'c' * 64))


def test_one_authorization_resolves_only_its_own_sessions(pg_settings, worker_settings):  # noqa: F811
    from interview_agent.evaluation.run_scope import sessions_for_authorization
    from interview_agent.api.__main__ import selector_loop
    import asyncio

    with client_for(pg_settings[0]) as client:
        client.headers['Origin'] = pg_settings[0].origin
        uid1 = signup(client)['user']['id']
        goal1 = create_goal(client)
        first, first_run = open_interview(client, goal1)
        view = client.get(f"/api/career-goals/{goal1['id']}/interviews/{first}").json()
        assert client.post(f"/api/career-goals/{goal1['id']}/interviews/{first}/stop",
                           json={'expected_version': view['version']},
                           headers={'Idempotency-Key': uuid4().hex}).status_code == 200
        second, second_run = open_interview(client, goal1)   # a second round on the same goal
        uid2 = signup(client)['user']['id']
        goal2 = create_goal(client)
        other, other_run = open_interview(client, goal2)

        run1, run2, run3 = (f'authorization-{uuid4().hex}' for _ in range(3))
        seed_call(pg_settings, run1, first_run)
        seed_call(pg_settings, run2, second_run)
        seed_call(pg_settings, run3, other_run)

        async def resolve(authorization):
            from psycopg import AsyncConnection
            from interview_agent.storage.config import Settings
            settings = Settings.load('.private/postgres/test.json')
            async with await AsyncConnection.connect(settings.database.conninfo()) as conn:
                return [str(item) for item in await sessions_for_authorization(conn, authorization)]

        first_sessions = asyncio.run(resolve(run1), loop_factory=selector_loop)
        second_sessions = asyncio.run(resolve(run2), loop_factory=selector_loop)
        third_sessions = asyncio.run(resolve(run3), loop_factory=selector_loop)
        # The same goal had two rounds: each authorization resolves only its own.
        assert first_sessions == [str(first)]
        assert second_sessions == [str(second)]
        # Cross-account isolation.
        assert str(other) not in first_sessions
        assert third_sessions == [str(other)]

        # Ambiguity is refused, not resolved by "first goal wins".
        ambiguous = f'authorization-{uuid4().hex}'
        seed_call(pg_settings, ambiguous, first_run)
        seed_call(pg_settings, ambiguous, other_run)
        with pytest.raises(ValueError, match='authorization_goal_ambiguous'):
            asyncio.run(resolve(ambiguous), loop_factory=selector_loop)
    query(pg_settings[1], 'DELETE FROM auth.users WHERE id IN (%s,%s) RETURNING id', (uid1, uid2))
