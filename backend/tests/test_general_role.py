"""The general role: a methodology-only pack, a full scripted chain, and no regression."""
import pytest

from interview_agent.interviews.catalog import pack
from interview_agent.question_banks.defaults import legacy_pack

from test_postgres import pg_settings  # noqa: F401  (pytest fixture reuse)
from test_worker import worker_settings  # noqa: F401  (pytest fixture reuse)


def test_the_general_pack_is_methodology_only():
    general = pack('general')
    topics = general['topics']
    assert set(topics) == {'general-tradeoff', 'general-troubleshooting',
                           'general-collaboration', 'general-quality-metrics'}
    text = ' '.join(f"{item['title']} {item['base']} {item['reference']}"
                    for item in topics.values()).lower()
    for forbidden in ('java', 'redis', 'langgraph', 'kafka', 'agent', 'volatile', 'spring'):
        assert forbidden not in text, forbidden
    assert general['semantic_scoring_eligible'] is False


def test_the_two_existing_roles_are_unchanged():
    java = pack('java-backend')
    ai = pack('ai-application')
    assert set(java['topics']) == {'java-concurrency', 'sql-isolation', 'redis-lock',
                                   'http-idempotency'}
    assert set(ai['topics']) == {'agent-tools', 'sql-isolation', 'redis-lock',
                                 'http-idempotency'}
    assert legacy_pack('java-backend')['sha256'] == java['sha256']


@pytest.mark.parametrize('recruitment,internship', [
    ('intern', True), ('实习', True), ('campus', False), ('experienced', False),
    ('full_time', False), ('', False), (None, False)])
def test_hr_wording_follows_the_recruitment_type(recruitment, internship):
    from interview_agent.interviews.catalog import hr_pack
    topics = hr_pack(recruitment)['topics']
    motivation = topics['hr-motivation']['base']
    availability = topics['hr-availability']['base']
    if internship:
        assert '实习' in motivation and '实习' in availability
    else:
        assert '实习' not in motivation and '实习' not in availability
        assert '这个岗位' in motivation and '工作几天' in availability
    # Every other HR topic is shared by both wordings.
    assert set(hr_pack(recruitment)['topic_order']) == {'hr-motivation', 'hr-collaboration',
                                                        'hr-growth', 'hr-availability'}


@pytest.mark.postgres
@pytest.mark.redis
def test_general_bank_import_and_scripted_chain(pg_settings, worker_settings):  # noqa: F811
    from test_interview_prep_repository import base, post
    from test_multistage import by_key, open_session, stop
    from test_multistage_arms import advance
    from test_postgres import client_for, signup
    from test_question_banks import imported, selected
    from uuid import uuid4

    with client_for(pg_settings[0]) as client:
        client.headers['Origin'] = pg_settings[0].origin
        user = signup(client)['user']['id']
        goal = post(client, '/api/career-goals/', {
            'message': '准备通用岗位面试', 'conditions': {'direction': '产品经理'}}).json()
        bank = imported(client, {'schema_version': 1, 'name': '通用题库', 'items': [
            {'item_id': 'product-1', 'roles': ['general'], 'kind': 'short_answer',
             'title': '需求优先级', 'question': '需求方和研发对优先级有分歧时，你怎样推进？',
             'reference': '先对齐目标和约束，再按影响面和成本排序，并记录决策依据。'}]})
        process = post(client, base(goal) + '/interview-processes',
                       {'expected_version': goal['version']}).json()
        prep = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                            process_id=process['id'], role='general',
                            question_banks=selected(bank))
        session_id = prep['session_id']
        path = f"/api/career-goals/{goal['id']}/interviews/{session_id}"
        advance(worker_settings, session_id)
        session = client.get(path).json()
        asked = [event for event in session['events'] if event['kind'] == 'question'][-1]
        answered = client.post(path + '/answers',
                               json={'expected_version': session['version'],
                                     'question_id': asked['id'],
                                     'text': '我会先对齐目标，再按影响面排序并记录依据。'},
                               headers={'Idempotency-Key': uuid4().hex})
        assert answered.status_code == 202, answered.text
        advance(worker_settings, session_id)
        stop(client, goal, session_id)
        final = client.get(path).json()
        assert final['observations'], final.get('run')
        review = client.get(f"/api/career-goals/{goal['id']}/interview-processes/current/review")
        assert review.status_code == 200, review.text
    from test_postgres import query
    query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (user,))
