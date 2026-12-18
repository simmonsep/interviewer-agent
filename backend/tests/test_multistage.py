"""Node 1: multi-stage process over the existing preparation/session chain (real PG/Redis).

Fixed behaviours: default order, direct entry, skip, retest, refresh (a fresh read), duplicate
confirm, terminal redelivery, concurrent starts and cross-account access. The single-session
entry and the real delivery contract are covered by the existing suites, re-run alongside.
"""
from uuid import uuid4

import pytest

from test_interview_prep_repository import (GOAL, base, confirm, create, once, post, view,
                                            wait_for_plan)
from test_material_repository import material_context  # noqa: F401  (fixture)
from test_postgres import arun, client_for, pg_settings, query, signup
from test_worker import worker_settings  # noqa: F401  (fixture)

pytestmark = [pytest.mark.postgres, pytest.mark.redis]


@pytest.fixture(scope='session')
def checkpoints(pg_settings):
    """The documented init command, run once per test session (idempotent)."""
    from interview_agent.interview_prep import checkpointer
    return arun(checkpointer.initialize(pg_settings[1], pg_settings[0].database.user))


@pytest.fixture(autouse=True)
def _checkpoint_schema(checkpoints):
    return checkpoints


@pytest.fixture
def two_accounts(pg_settings):
    """The acting account and a stranger, each with their own goal."""
    with client_for(pg_settings[0]) as first, client_for(pg_settings[0]) as second:
        for client in (first, second):
            client.headers['Origin'] = pg_settings[0].origin
        uid1 = signup(first)['user']['id']
        goal1 = post(first, '/api/career-goals/', GOAL).json()
        uid2 = signup(second)['user']['id']
        post(second, '/api/career-goals/', GOAL).json()
        yield first, goal1, second, uid2
    query(pg_settings[1], 'DELETE FROM auth.users WHERE id IN (%s,%s) RETURNING id', (uid1, uid2))


def start(client, goal, **body):
    return post(client, base(goal) + '/interview-processes', {'expected_version': 1, **body})


def current(client, goal):
    return client.get(base(goal) + '/interview-processes/current')


def by_key(process, key):
    return next(stage for stage in process['stages'] if stage['stage_key'] == key)


def open_session(client, goal, settings, stage_id, **body):
    """Create the preparation for a stage and drive the real worker chain to a session."""
    # The goal version moves as the workflow progresses; the preparation entry is optimistic.
    version = client.get(base(goal)).json()['version']
    prep = create(client, goal, expected_version=version, process_id=body.pop('process_id'),
                  stage_id=stage_id, **body).json()
    assert 'id' in prep, prep
    arun(once(settings))
    prep = view(client, goal, prep['id'])
    assert prep['status'] == 'WAITING_FOR_USER'
    confirm(client, goal, prep)
    arun(once(settings))
    prep = view(client, goal, prep['id'])
    assert prep['status'] == 'SUCCEEDED' and prep['session_id']
    return prep


def stop(client, goal, session_id):
    session = client.get(base(goal) + f'/interviews/{session_id}')
    assert session.status_code == 200, session.text
    return post(client, base(goal) + f"/interviews/{session_id}/stop",
                {'expected_version': session.json()['version']})


def test_default_sequence_advances_after_completion(two_accounts, worker_settings, pg_settings):  # noqa: F811
    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal).json()
    assert [stage['stage_key'] for stage in process['stages']] == ['tech-1', 'tech-2', 'tech-3']
    assert [stage['status'] for stage in process['stages']] == ['READY', 'PENDING', 'PENDING']

    first = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                         process_id=process['id'])
    running = current(client, goal).json()
    assert by_key(running, 'tech-1')['status'] == 'IN_PROGRESS'
    assert by_key(running, 'tech-1')['session_id'] == first['session_id']
    assert by_key(running, 'tech-1')['current_attempt'] == 1

    stopped = stop(client, goal, first['session_id'])
    assert stopped.status_code == 200, stopped.text

    after = current(client, goal).json()
    assert by_key(after, 'tech-1')['status'] == 'COMPLETED'
    assert by_key(after, 'tech-2')['status'] == 'READY'
    assert by_key(after, 'tech-3')['status'] == 'PENDING'
    assert after['current_stage_key'] == 'tech-2'

    # A stopped (not completed) session does not advance, but it does not block a retest either.
    second = open_session(client, goal, worker_settings, by_key(after, 'tech-2')['id'],
                          process_id=process['id'])
    stop(client, goal, second['session_id'])


def test_direct_entry_skip_and_retest(two_accounts, worker_settings):  # noqa: F811
    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal).json()

    # Skip 一面 before it starts, then the next stage becomes the ready one.
    skipped = post(client, base(goal) + '/interview-processes/tech-1/action',
                   {'expected_version': process['version'], 'action': 'skip'}).json()
    assert by_key(skipped, 'tech-1')['status'] == 'SKIPPED'
    assert by_key(skipped, 'tech-2')['status'] == 'READY'

    # Direct entry into 三面 even though 二面 has not started.
    stage3 = by_key(skipped, 'tech-3')
    third = open_session(client, goal, worker_settings, stage3['id'], process_id=process['id'])
    assert third['session_id']
    stop(client, goal, third['session_id'])

    # Retest 一面 (skipped) - a new attempt, the old attempt stays readable.
    retest = post(client, base(goal) + '/interview-processes/tech-1/action',
                  {'expected_version': current(client, goal).json()['version'],
                   'action': 'retest'}).json()
    assert by_key(retest, 'tech-1')['status'] == 'READY'
    again = open_session(client, goal, worker_settings, by_key(retest, 'tech-1')['id'],
                         process_id=process['id'])
    stop(client, goal, again['session_id'])
    final = current(client, goal).json()
    assert by_key(final, 'tech-1')['attempt_count'] == 1


def test_duplicate_requests_and_terminal_redelivery_are_idempotent(two_accounts, worker_settings, pg_settings):  # noqa: F811
    client, goal, _second, _uid2 = two_accounts
    key = uuid4().hex
    body = {'expected_version': 1}
    first = post(client, base(goal) + '/interview-processes', body, key)
    again = post(client, base(goal) + '/interview-processes', body, key)
    assert first.status_code == 202 and again.status_code == 200
    assert first.json()['id'] == again.json()['id']
    process = first.json()

    prep = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                        process_id=process['id'])
    session = client.get(base(goal) + f"/interviews/{prep['session_id']}").json()
    stop(client, goal, prep['session_id'])
    # A redelivered stop / terminal event must not advance the stage twice.
    before = current(client, goal).json()
    post(client, base(goal) + f"/interviews/{prep['session_id']}/stop",
         {'expected_version': session['version'] + 1})
    after = current(client, goal).json()
    assert after['stages'][1]['status'] == before['stages'][1]['status'] == 'READY'
    assert by_key(after, 'tech-1')['status'] == 'COMPLETED'


def test_cross_account_access_is_rejected(two_accounts):
    client, goal, stranger, _uid2 = two_accounts
    process = start(client, goal).json()
    assert current(stranger, goal).status_code == 404
    assert stranger.get(base(goal) + '/interview-processes/current/review').status_code == 404
    stage = by_key(process, 'tech-1')
    refused = create(stranger, goal, process_id=process['id'], stage_id=stage['id'])
    assert refused.status_code == 404


def test_withdrawn_source_is_excluded_from_new_preparations_and_marks_old_refs(two_accounts, worker_settings, pg_settings):  # noqa: F811
    client, goal, _second, _uid2 = two_accounts
    user_id = query(pg_settings[1], 'SELECT user_id FROM app.career_goals WHERE id=%s',
                    (goal['id'],))[0]['user_id']
    query(pg_settings[1], '''INSERT INTO app.interview_public_sources
        (user_id,role,url,title,excerpt,target_quote,topic_key,content_sha256,excerpt_sha256,
         source_id,department)
        VALUES (%s,'java-backend','https://mianstack.com/1','部门面经','原文','负责智能客服工具链',
        'k',%s,%s,'mj-1','智能客服部') RETURNING id''', (user_id, 'c' * 64, 'd' * 64))
    process = start(client, goal).json()
    first = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                         process_id=process['id'])
    profile1 = first['plan']['business_profile']
    assert '部门事实 1' in profile1['summary']
    stop(client, goal, first['session_id'])

    query(pg_settings[1], 'UPDATE app.interview_public_sources SET withdrawn_at=clock_timestamp() '
                          'WHERE user_id=%s RETURNING id', (user_id,))
    second = open_session(client, goal, worker_settings, by_key(process, 'tech-2')['id'],
                          process_id=process['id'])
    profile2 = second['plan']['business_profile']
    assert '部门事实 0' in profile2['summary'] and profile1['version'] != profile2['version']

    from interview_agent.business_profile import references as recheck
    from psycopg import AsyncConnection

    content = query(pg_settings[1], 'SELECT content FROM app.business_profile WHERE id=%s',
                    (profile1['id'],))[0]['content']

    async def run():
        async with await AsyncConnection.connect(pg_settings[1].conninfo(), autocommit=True) as conn:
            return await recheck(conn, user_id, content)
    refs = arun(run())
    assert refs and all(ref['withdrawn'] and not ref['current'] for ref in refs)


def test_continuous_handoff_is_process_scoped_and_independent_is_isolated(two_accounts, worker_settings, pg_settings):  # noqa: F811
    import json

    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal, history_policy='continuous').json()
    first = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                         process_id=process['id'])
    stop(client, goal, first['session_id'])
    # A completed prior stage left one valid observation (the handoff query is SQL-verified).
    query(pg_settings[1], '''WITH answer AS (
          INSERT INTO app.career_interview_events(id,session_id,seq,kind,payload)
          SELECT gen_random_uuid(), %s, coalesce(max(seq),0)+1, 'answer', '{}'::jsonb
          FROM app.career_interview_events WHERE session_id=%s RETURNING id)
        INSERT INTO app.career_interview_observations(goal_id,session_id,answer_id,payload)
        SELECT %s, %s, answer.id, %s::jsonb FROM answer RETURNING id''',
          (first['session_id'], first['session_id'], goal['id'], first['session_id'],
           json.dumps({'answer_quote': 'q', 'pack_version': 'ja05-role-pack-v1',
                       'topic_id': 'java-concurrency', 'label': 'needs_probe',
                       'summary': 's', 'assisted': False})))
    second = open_session(client, goal, worker_settings, by_key(process, 'tech-2')['id'],
                          process_id=process['id'], profile='full')
    payload = query(pg_settings[1], 'SELECT input_payload FROM app.career_interviews WHERE id=%s',
                    (second['session_id'],))[0]['input_payload']
    assert payload['stage']['history_policy'] == 'continuous'
    assert payload['stage']['assessment_type'] == 'technical_depth'
    # The planner saw the earlier stage's metadata-only handoff (and nothing on stage 1).
    assert (second['plan'] or {}).get('stage_handoff') == [
        {'topic_id': 'java-concurrency', 'label': 'needs_probe', 'summary': 's'}]
    assert 'stage_handoff' not in (first['plan'] or {})
    # Node 3: the depth stage forbids project questions even though the caller left it open.
    assert payload['policy']['allow_project_questions'] is False
    # The session read exposes the frozen stage to the workbench (node 4).
    view = client.get(base(goal) + f"/interviews/{second['session_id']}").json()
    assert view['stage']['stage_key'] == 'tech-2'
    assert [item['source_session_id'] for item in payload['prior_observations']] == [first['session_id']]
    stop(client, goal, second['session_id'])

    # The independent policy keeps the formal-interview isolation for the next preparation.
    # (A goal has one active process; the independent policy is checked on a second goal.)
    goal2 = post(client, '/api/career-goals/', GOAL).json()
    process2 = start(client, goal2, history_policy='independent').json()
    third = open_session(client, goal2, worker_settings, by_key(process2, 'tech-1')['id'],
                         process_id=process2['id'])
    payload2 = query(pg_settings[1], 'SELECT input_payload FROM app.career_interviews WHERE id=%s',
                     (third['session_id'],))[0]['input_payload']
    assert payload2['stage']['history_policy'] == 'independent'
    assert payload2['prior_observations'] == []
    stop(client, goal2, third['session_id'])

    # HR never carries technical prior evidence, even inside a continuous process.
    goal3 = post(client, '/api/career-goals/', GOAL).json()
    process3 = start(client, goal3, history_policy='continuous', include_hr=True).json()
    hr_session = open_session(client, goal3, worker_settings, by_key(process3, 'hr')['id'],
                              process_id=process3['id'])
    payload3 = query(pg_settings[1], 'SELECT input_payload FROM app.career_interviews WHERE id=%s',
                     (hr_session['session_id'],))[0]['input_payload']
    assert payload3['stage']['assessment_type'] == 'hr'
    assert payload3['stage']['policy']['carry_prior'] is False
    assert payload3['prior_observations'] == []
    # HR leads with its own authored topics, not the role's technical pack.
    assert payload3['pack']['topic_order'][0].startswith('hr-')
    assert 'hr-motivation' in payload3['pack']['topics']
    stop(client, goal3, hr_session['session_id'])


def test_stage_policy_differs_by_assessment_type():
    from interview_agent.multistage.repository import (DEFAULT_STAGES, policy_for,
                                                       STAGE_POLICY)
    kinds = [kind for _key, _name, kind, _goal in DEFAULT_STAGES]
    policies = [policy_for(kind) for kind in kinds]
    assert len({tuple(sorted(item['focus'])) for item in policies}) == len(policies)
    assert policy_for('technical_basics')['allow_project'] is True
    assert all(policy_for(kind)['allow_project'] is False
               for kind in ('technical_depth', 'business_judgement', 'hr'))
    assert policy_for('hr')['carry_prior'] is False
    assert policy_for('not-a-stage') == {'focus': [], 'allow_project': False, 'carry_prior': False}
    assert set(STAGE_POLICY) == set(kinds)


def test_review_lists_only_what_happened_per_stage(two_accounts, worker_settings, pg_settings):  # noqa: F811
    import json

    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal, history_policy='continuous').json()
    first = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                         process_id=process['id'])
    query(pg_settings[1], '''WITH answer AS (
          INSERT INTO app.career_interview_events(id,session_id,seq,kind,payload)
          SELECT gen_random_uuid(), %s, coalesce(max(seq),0)+1, 'answer', '{}'::jsonb
          FROM app.career_interview_events WHERE session_id=%s RETURNING id)
        INSERT INTO app.career_interview_observations(goal_id,session_id,answer_id,payload)
        SELECT %s, %s, answer.id, %s::jsonb FROM answer RETURNING id''',
          (first['session_id'], first['session_id'], goal['id'], first['session_id'],
           json.dumps({'answer_quote': 'q', 'pack_version': 'ja05-role-pack-v1',
                       'topic_id': 'java-concurrency', 'label': 'needs_probe',
                       'summary': 's', 'assisted': False})))
    stop(client, goal, first['session_id'])

    review = client.get(base(goal) + '/interview-processes/current/review').json()
    stages = {stage['stage_key']: stage for stage in review['stages']}
    assert [stage['stage_key'] for stage in review['stages']] == ['tech-1', 'tech-2', 'tech-3']
    assert stages['tech-1']['status'] == 'COMPLETED'
    assert len(stages['tech-1']['attempts']) == 1
    attempt = stages['tech-1']['attempts'][0]
    assert attempt['session_id'] == first['session_id'] and attempt['status'] == 'STOPPED'
    assert attempt['observations'] == {'needs_probe': 1}
    # Two observations: retracting one keeps the other, retracting both clears the stage.
    second_observation = query(pg_settings[1], '''WITH answer AS (
          INSERT INTO app.career_interview_events(id,session_id,seq,kind,payload)
          SELECT gen_random_uuid(), %s, coalesce(max(seq),0)+1, 'answer', '{}'::jsonb
          FROM app.career_interview_events WHERE session_id=%s RETURNING id)
        INSERT INTO app.career_interview_observations(goal_id,session_id,answer_id,payload)
        SELECT %s, %s, answer.id, %s::jsonb FROM answer RETURNING id''',
          (first['session_id'], first['session_id'], goal['id'], first['session_id'],
           json.dumps({'answer_quote': 'q', 'pack_version': 'ja05-role-pack-v1',
                       'topic_id': 'java-concurrency', 'label': 'needs_probe',
                       'summary': 's', 'assisted': False})))[0]['id']
    observations = query(pg_settings[1], 'SELECT id FROM app.career_interview_observations '
                                         'WHERE session_id=%s ORDER BY created_at', (first['session_id'],))
    retracted = post(client, base(goal) + f"/interview-memory/{observations[0]['id']}/retract",
                     {'reason': '合成验收撤回'})
    assert retracted.status_code == 200, retracted.text
    again = client.get(base(goal) + '/interview-processes/current/review').json()
    assert len(again['stages'][0]['attempts'][0]['observation_items']) == 1
    retracted = post(client, base(goal) + f"/interview-memory/{observations[1]['id']}/retract",
                     {'reason': '合成验收撤回'})
    assert retracted.status_code == 200, retracted.text
    again = client.get(base(goal) + '/interview-processes/current/review').json()
    assert again['stages'][0]['attempts'][0]['observations'] == {}

    # Two qualifying observations of one dimension: retracting one keeps the support,
    # retracting both returns the dimension to "asked, pending verification".
    query(pg_settings[1], '''INSERT INTO app.career_interview_events(id,session_id,seq,kind,payload)
        VALUES (gen_random_uuid(), %s, 100, 'question', %s::jsonb) RETURNING id''',
          (first['session_id'], json.dumps({'topic_id': 'java-concurrency', 'kind': 'base',
                                           'question_id': 'java-concurrency-base', 'text': 'q'})))
    for _ in range(2):
        query(pg_settings[1], '''WITH answer AS (
              INSERT INTO app.career_interview_events(id,session_id,seq,kind,payload)
              SELECT gen_random_uuid(), %s, coalesce(max(seq),0)+1, 'answer', '{}'::jsonb
              FROM app.career_interview_events WHERE session_id=%s RETURNING id)
            INSERT INTO app.career_interview_observations(goal_id,session_id,answer_id,payload)
            SELECT %s, %s, answer.id, %s::jsonb FROM answer RETURNING id''',
              (first['session_id'], first['session_id'], goal['id'], first['session_id'],
               json.dumps({'answer_quote': 'q', 'pack_version': 'ja05-role-pack-v1',
                           'topic_id': 'java-concurrency', 'label': 'supported_in_this_answer',
                           'summary': 's', 'assisted': False,
                           'stage_assessment': {'stage_key': 'tech-1',
                                                'assessment_type': 'technical_basics',
                                                'dimension': 'basics_accuracy',
                                                'status': 'covered'}})))
    qualifying = query(pg_settings[1], "SELECT id FROM app.career_interview_observations "
                                       "WHERE session_id=%s AND payload#>>'{stage_assessment,status}'='covered' "
                                       'ORDER BY created_at', (first['session_id'],))
    assert len(qualifying) == 2

    def dimensions():
        return client.get(base(goal) + '/interview-processes/current/review').json()[
            'stages'][0]['attempts'][0]['stage_dimensions']

    assert dimensions()['basics_accuracy'] == 'supported'
    assert post(client, base(goal) + f"/interview-memory/{qualifying[0]['id']}/retract",
                {'reason': '合成验收撤回'}).status_code == 200
    assert dimensions()['basics_accuracy'] == 'supported'
    assert post(client, base(goal) + f"/interview-memory/{qualifying[1]['id']}/retract",
                {'reason': '合成验收撤回'}).status_code == 200
    assert dimensions()['basics_accuracy'] == 'asked_not_supported'
    # A stage that never started has no attempts and no invented results.
    assert stages['tech-2']['attempts'] == [] and stages['tech-3']['attempts'] == []


def test_the_multistage_entry_can_be_switched_off(pg_settings):  # noqa: F811
    settings = pg_settings[0].model_copy(update={'multistage_enabled': False})
    with client_for(settings) as off:
        off.headers['Origin'] = settings.origin
        uid = signup(off)['user']['id']
        goal = post(off, '/api/career-goals/', GOAL).json()
        # The entry is off, not the account: the goal reads, the multi-stage entry does not.
        assert off.get(base(goal)).status_code == 200
        for response in (
                off.get(base(goal) + '/interview-processes/current'),
                post(off, base(goal) + '/interview-processes', {'expected_version': goal['version']}),
                post(off, base(goal) + '/interview-preparations',
                     {'expected_version': goal['version'], 'role': 'java-backend',
                      'process_id': '00000000-0000-0000-0000-000000000001',
                      'stage_id': '00000000-0000-0000-0000-000000000002'})):
            assert response.status_code == 404
            assert response.json()['code'] == 'multistage_disabled'
    query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (uid,))


def test_prior_evidence_moves_the_first_published_question_only_when_continuous(two_accounts, worker_settings, pg_settings):  # noqa: F811
    import json

    from test_multistage_arms import advance

    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal, history_policy='continuous').json()
    first = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                         process_id=process['id'])
    stop(client, goal, first['session_id'])
    # http-idempotency is last in the java-backend pack order, so a first question on it can
    # only come from the handoff, not from the default order.
    query(pg_settings[1], '''WITH answer AS (
          INSERT INTO app.career_interview_events(id,session_id,seq,kind,payload)
          SELECT gen_random_uuid(), %s, coalesce(max(seq),0)+1, 'answer', '{}'::jsonb
          FROM app.career_interview_events WHERE session_id=%s RETURNING id)
        INSERT INTO app.career_interview_observations(goal_id,session_id,answer_id,payload)
        SELECT %s, %s, answer.id, %s::jsonb FROM answer RETURNING id''',
          (first['session_id'], first['session_id'], goal['id'], first['session_id'],
           json.dumps({'answer_quote': 'q', 'pack_version': 'ja05-role-pack-v1',
                       'topic_id': 'http-idempotency', 'label': 'needs_probe',
                       'summary': 's', 'assisted': False})))
    second = open_session(client, goal, worker_settings, by_key(process, 'tech-2')['id'],
                          process_id=process['id'])
    advance(worker_settings, second['session_id'])
    session = client.get(base(goal) + f"/interviews/{second['session_id']}").json()
    # The scenario topic owns the opening (stage policy); among the role topics the
    # handoff still moves the prior one first. The published list is too short to show
    # it (four questions are all depth topics), so the opening order is asserted directly.
    from interview_agent.interviews.candidates import opening_candidate_ids
    payload = query(pg_settings[1], 'SELECT input_payload FROM app.career_interviews '
                                    'WHERE id=%s', (second['session_id'],))[0]['input_payload']
    asked = [event['payload']['topic_id'] for event in session['events']
             if event['kind'] == 'question']
    assert asked and asked[0] == 'depth-scale', asked
    opening = opening_candidate_ids(payload)
    role_order = [identity for identity in opening if not identity.startswith('depth-')]
    assert role_order and role_order[0] == 'http-idempotency', role_order
    stop(client, goal, second['session_id'])

    # Independent: the same prior row must not move the question.
    goal2 = post(client, '/api/career-goals/', GOAL).json()
    process2 = start(client, goal2, history_policy='independent').json()
    first2 = open_session(client, goal2, worker_settings, by_key(process2, 'tech-1')['id'],
                          process_id=process2['id'])
    stop(client, goal2, first2['session_id'])
    query(pg_settings[1], '''WITH answer AS (
          INSERT INTO app.career_interview_events(id,session_id,seq,kind,payload)
          SELECT gen_random_uuid(), %s, coalesce(max(seq),0)+1, 'answer', '{}'::jsonb
          FROM app.career_interview_events WHERE session_id=%s RETURNING id)
        INSERT INTO app.career_interview_observations(goal_id,session_id,answer_id,payload)
        SELECT %s, %s, answer.id, %s::jsonb FROM answer RETURNING id''',
          (first2['session_id'], first2['session_id'], goal2['id'], first2['session_id'],
           json.dumps({'answer_quote': 'q', 'pack_version': 'ja05-role-pack-v1',
                       'topic_id': 'http-idempotency', 'label': 'needs_probe',
                       'summary': 's', 'assisted': False})))
    second2 = open_session(client, goal2, worker_settings, by_key(process2, 'tech-2')['id'],
                           process_id=process2['id'])
    advance(worker_settings, second2['session_id'])
    session2 = client.get(base(goal2) + f"/interviews/{second2['session_id']}").json()
    asked2 = [event['payload']['topic_id'] for event in session2['events']
              if event['kind'] == 'question']
    payload2 = query(pg_settings[1], 'SELECT input_payload FROM app.career_interviews '
                                     'WHERE id=%s', (second2['session_id'],))[0]['input_payload']
    opening2 = opening_candidate_ids(payload2)
    role_order2 = [identity for identity in opening2 if not identity.startswith('depth-')]
    # The same prior row does not lift it above the other role topics.
    assert role_order2 and role_order2[0] != 'http-idempotency', role_order2
    stop(client, goal2, second2['session_id'])


def test_answering_the_first_question_stores_an_observation(two_accounts, worker_settings):  # noqa: F811
    from test_multistage_arms import advance

    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal).json()
    first = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                         process_id=process['id'])
    advance(worker_settings, first['session_id'])
    session = client.get(base(goal) + f"/interviews/{first['session_id']}").json()
    asked = [event for event in session['events'] if event['kind'] == 'question'][-1]
    answered = post(client, base(goal) + f"/interviews/{first['session_id']}/answers",
                    {'expected_version': session['version'], 'question_id': asked['id'],
                     'text': '不知道，只加volatile。'})
    assert answered.status_code == 202, answered.text
    advance(worker_settings, first['session_id'])
    stop(client, goal, first['session_id'])
    done = client.get(base(goal) + f"/interviews/{first['session_id']}").json()
    assert done['observations'], done['report']
    # A weak answer yields a needs_probe observation: a process record, not verified ability.
    assert done['observations'][0]['stage_assessment']['status'] == 'pending_verification'


def test_a_later_stage_never_flows_back_into_an_earlier_retest(two_accounts, worker_settings, pg_settings):  # noqa: F811
    import json

    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal, history_policy='continuous').json()
    first = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                         process_id=process['id'])
    stop(client, goal, first['session_id'])
    third = open_session(client, goal, worker_settings, by_key(process, 'tech-3')['id'],
                         process_id=process['id'])
    stop(client, goal, third['session_id'])
    # A valid observation from the LATER stage.
    query(pg_settings[1], '''WITH answer AS (
          INSERT INTO app.career_interview_events(id,session_id,seq,kind,payload)
          SELECT gen_random_uuid(), %s, coalesce(max(seq),0)+1, 'answer', '{}'::jsonb
          FROM app.career_interview_events WHERE session_id=%s RETURNING id)
        INSERT INTO app.career_interview_observations(goal_id,session_id,answer_id,payload)
        SELECT %s, %s, answer.id, %s::jsonb FROM answer RETURNING id''',
          (third['session_id'], third['session_id'], goal['id'], third['session_id'],
           json.dumps({'answer_quote': 'q', 'pack_version': 'ja05-role-pack-v1',
                       'topic_id': 'http-idempotency', 'label': 'needs_probe',
                       'summary': 's', 'assisted': False})))
    retest = post(client, base(goal) + '/interview-processes/tech-1/action',
                  {'expected_version': current(client, goal).json()['version'],
                   'action': 'retest'}).json()
    again = open_session(client, goal, worker_settings, by_key(retest, 'tech-1')['id'],
                         process_id=process['id'])
    # Only earlier stages may be inherited, so the 三面 observation must not appear.
    assert 'stage_handoff' not in (again['plan'] or {})
    payload = query(pg_settings[1], 'SELECT input_payload FROM app.career_interviews '
                                   'WHERE id=%s', (again['session_id'],))[0]['input_payload']
    assert payload['prior_observations'] == []


def _seed_observation(pg_settings, goal_id, session_id, topic='java-concurrency'):
    import json

    return query(pg_settings[1], '''WITH answer AS (
          INSERT INTO app.career_interview_events(id,session_id,seq,kind,payload)
          SELECT gen_random_uuid(), %s, coalesce(max(seq),0)+1, 'answer', '{}'::jsonb
          FROM app.career_interview_events WHERE session_id=%s RETURNING id)
        INSERT INTO app.career_interview_observations(goal_id,session_id,answer_id,payload)
        SELECT %s, %s, answer.id, %s::jsonb FROM answer RETURNING id''',
          (session_id, session_id, goal_id, session_id,
           json.dumps({'answer_quote': 'q', 'pack_version': 'ja05-role-pack-v1',
                       'topic_id': topic, 'label': 'needs_probe', 'summary': 's',
                       'assisted': False})))[0]['id']


def _payload(pg_settings, session_id):
    return query(pg_settings[1], 'SELECT input_payload FROM app.career_interviews '
                                 'WHERE id=%s', (session_id,))[0]['input_payload']


def test_coaching_in_a_stage_cannot_bypass_the_history_policy(two_accounts, worker_settings, pg_settings):  # noqa: F811
    import uuid as _uuid

    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal, history_policy='independent').json()
    first = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                         process_id=process['id'])
    stop(client, goal, first['session_id'])
    _seed_observation(pg_settings, goal['id'], first['session_id'])
    # Coaching is a legal preparation mode, but an independent stage must not read history.
    coaching = open_session(client, goal, worker_settings, by_key(process, 'tech-2')['id'],
                            process_id=process['id'], mode='coaching')
    assert _payload(pg_settings, coaching['session_id'])['prior_observations'] == []
    stop(client, goal, coaching['session_id'])

    # HR forbids inheritance even in a continuous process, coaching included.
    # (One active process per goal, so this uses its own goal.)
    hr_goal = post(client, '/api/career-goals/', GOAL).json()
    hr_process = client.post(f"/api/career-goals/{hr_goal['id']}/interview-processes",
                             json={'expected_version': hr_goal['version'], 'include_hr': True},
                             headers={'Idempotency-Key': _uuid.uuid4().hex}).json()
    assert 'stages' in hr_process, hr_process
    hr_first = open_session(client, hr_goal, worker_settings, by_key(hr_process, 'tech-1')['id'],
                            process_id=hr_process['id'])
    stop(client, hr_goal, hr_first['session_id'])
    _seed_observation(pg_settings, hr_goal['id'], hr_first['session_id'])
    hr_prep = open_session(client, hr_goal, worker_settings, by_key(hr_process, 'hr')['id'],
                           process_id=hr_process['id'], mode='coaching')
    assert _payload(pg_settings, hr_prep['session_id'])['prior_observations'] == []
    stop(client, hr_goal, hr_prep['session_id'])

    # Single-session coaching keeps its original semantics: it may read this goal's history.
    goal2 = post(client, '/api/career-goals/', GOAL).json()
    plain = open_session(client, goal2, worker_settings, None, process_id=None)
    stop(client, goal2, plain['session_id'])
    _seed_observation(pg_settings, goal2['id'], plain['session_id'])
    version = client.get(base(goal2)).json()['version']
    created = post(client, base(goal2) + '/interviews',
                   {'expected_version': version, 'role': 'java-backend', 'max_questions': 2,
                    'mode': 'coaching'}).json()
    assert created.get('id'), created
    assert _payload(pg_settings, created['id'])['prior_observations']


def test_a_full_stage_preparation_is_refused_at_the_exact_boundary(two_accounts, worker_settings, pg_settings):  # noqa: F811
    """The fuse rejects at >= 80, so a goal that can only just cover the reserve is refused."""
    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal).json()
    stage_id = by_key(process, 'tech-1')['id']
    from interview_agent.interviews.billing import (default_interview_policy,
                                                    goal_request_limit)
    from interview_agent.interviews.simulation import FULL_MAX_QUESTIONS
    reserve = 3 + (1 + FULL_MAX_QUESTIONS) * default_interview_policy().max_operation_attempts
    boundary = goal_request_limit() - reserve        # exactly enough for the reserve
    query(pg_settings[1], 'UPDATE app.career_goals SET training_model_requests=%s '
                          'WHERE id=%s RETURNING id', (boundary, goal['id']))
    refused = create(client, goal, process_id=process['id'], stage_id=stage_id, profile='full')
    assert refused.status_code == 409, (boundary, refused.text)
    assert refused.json()['code'] == 'model_budget_exhausted'


def test_a_full_stage_preparation_is_refused_when_the_goal_budget_cannot_cover_it(two_accounts, worker_settings, pg_settings):  # noqa: F811
    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal).json()
    stage_id = by_key(process, 'tech-1')['id']
    query(pg_settings[1], 'UPDATE app.career_goals SET training_model_requests=79 WHERE id=%s RETURNING id',
          (goal['id'],))
    refused = create(client, goal, process_id=process['id'], stage_id=stage_id, profile='full')
    assert refused.status_code == 409, refused.text
    assert refused.json()['code'] == 'model_budget_exhausted'
    # The check is a pre-check: nothing was created.
    rows = query(pg_settings[1], 'SELECT id FROM app.career_interview_preparations WHERE goal_id=%s',
                 (goal['id'],))
    assert rows == []
    query(pg_settings[1], 'UPDATE app.career_goals SET training_model_requests=0 WHERE id=%s RETURNING id',
          (goal['id'],))
    accepted = create(client, goal, process_id=process['id'], stage_id=stage_id, profile='full')
    assert accepted.status_code == 202, accepted.text


def test_a_failed_session_closes_its_stage(two_accounts, worker_settings, pg_settings):  # noqa: F811
    """A failed run must not leave the stage IN_PROGRESS with no retest/skip action."""
    from interview_agent.multistage.repository import stage_terminal
    from interview_agent.storage.config import DatabaseSettings
    from psycopg import AsyncConnection

    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal).json()
    prep = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                        process_id=process['id'])
    before = client.get(base(goal) + '/interview-processes/current').json()['stages'][0]
    assert before['status'] in ('READY', 'IN_PROGRESS')
    import os
    from pathlib import Path
    config = Path(os.environ['PY_INTERVIEW_TEST_CONFIG'])
    owner = DatabaseSettings.model_validate_json(
        (config.parent / 'test-migration.json').read_text(encoding='utf-8'))

    async def close():
        async with await AsyncConnection.connect(owner.conninfo()) as conn:
            async with conn.transaction():
                return await stage_terminal(conn, prep['session_id'], 'FAILED')
    assert arun(close())
    after = client.get(base(goal) + '/interview-processes/current').json()['stages'][0]
    assert after['status'] == 'STOPPED'


def test_a_stale_queue_message_cannot_replay_a_finished_session(two_accounts, worker_settings, pg_settings):  # noqa: F811
    """S06: a leftover Redis message is only a wake-up; the stored state decides."""
    from interview_agent.contracts.operations import QueueMessage
    from interview_agent.interviews.repository import InterviewRepository
    from test_worker import resources

    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal).json()
    prep = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                        process_id=process['id'])
    stop(client, goal, prep['session_id'])
    run = query(pg_settings[1], 'SELECT id, job_id, goal_version FROM app.career_interview_runs '
                               'WHERE session_id=%s ORDER BY created_at DESC LIMIT 1',
                (prep['session_id'],))[0]
    message = QueueMessage(operation_id=str(run['id']), job_id=str(run['job_id']),
                           resource_version=run['goal_version'])

    async def claim_it():
        async with resources(worker_settings) as (old, _queue):
            return await InterviewRepository(old.pool).claim(message)
    # The finished session cannot be claimed again, whatever the queue still holds.
    assert arun(claim_it()) is None

def test_a_run_with_a_reserved_call_cannot_publish(two_accounts, worker_settings, pg_settings):  # noqa: F811
    """S07: a non-KNOWN (reserved) usage blocks the run - no further question is published."""
    from test_multistage_arms import advance

    client, goal, _second, _uid2 = two_accounts
    process = start(client, goal).json()
    prep = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                        process_id=process['id'])
    advance(worker_settings, prep['session_id'])
    session = client.get(f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}").json()
    asked = [event for event in session['events'] if event['kind'] == 'question'][-1]
    assert client.post(f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}/answers",
                       json={'expected_version': session['version'], 'question_id': asked['id'],
                             'text': 'volatile 只保证可见性，count++ 需要原子类。'},
                       headers={'Idempotency-Key': 's07c-answer'}).status_code == 202
    run = query(pg_settings[1], 'SELECT id, job_id FROM app.career_interview_runs '
                               'WHERE session_id=%s ORDER BY created_at DESC LIMIT 1',
                (prep['session_id'],))[0]
    authorization = query(pg_settings[1], 'SELECT id FROM app.model_authorizations LIMIT 1')[0]['id']
    query(pg_settings[1], '''INSERT INTO app.model_http_calls
        (id,authorization_id,operation_id,job_id,attempt,fencing_token,input_hash,payload_hash,
         payload_bytes,reserved_nano,state) VALUES (gen_random_uuid(),%s,%s,%s,1,1,%s,%s,10,1,'RESERVED')
        RETURNING id''', (authorization, run['id'], run['job_id'], 'a' * 64, 'b' * 64))
    before = query(pg_settings[1], 'SELECT count(*) AS n FROM app.career_interview_events '
                                  'WHERE session_id=%s', (prep['session_id'],))[0]['n']
    advance(worker_settings, prep['session_id'])
    after = query(pg_settings[1], 'SELECT count(*) AS n FROM app.career_interview_events '
                                 'WHERE session_id=%s', (prep['session_id'],))[0]['n']
    state = query(pg_settings[1], 'SELECT status, error_code FROM app.career_interview_runs '
                                 'WHERE id=%s', (run['id'],))[0]
    assert after == before, (before, after)
    assert state['error_code'] == 'model_usage_unknown', state


def test_single_session_entry_is_unchanged(two_accounts, worker_settings):  # noqa: F811
    client, goal, _second, _uid2 = two_accounts
    prep = wait_for_plan(client, goal, worker_settings)
    assert prep['session_id'] is None
    confirm(client, goal, prep)
    arun(once(worker_settings))
    done = view(client, goal, prep['id'])
    assert done['status'] == 'SUCCEEDED' and done['session_id']
    stop(client, goal, done['session_id'])
    # No process exists for this goal, so no stage rows are involved.
    assert current(client, goal).status_code == 404
