import pytest

from interview_agent.interviews.familiarity import VERSION, available_questions, confirmed, optional_topics


@pytest.mark.parametrize(('text', 'expected'), [
    ('了解，我在测试环境部署过。', True),
    ('我在项目里用过。', True),
    ('嗯，了解一点。', True),
    ('有的。', True),
    ('没用过，但了解基本原理。', True),
    ('不太了解，也没实际用过。', False),
    ('未使用过。', False),
    ('我只是听说过。', False),
    ('同事部署过，我没有。', False),
    ('我同事部署过。', False),
    ('我没有真的了解。', False),
    ('我想了解一下。', False),
    ('可能接触过？', False),
])
def test_only_clear_self_reports_unlock_a_bonus_question(text, expected):
    assert confirmed(text) is expected


def test_bonus_check_leaves_room_for_core_and_cannot_be_reopened_with_another_candidate():
    rows = [{'id':'r1', 'importance':'core', 'candidates':{'required':'role_pack', 'shared':'role_pack'}},
            {'id':'r2', 'importance':'optional', 'candidates':{'first':'jd_generated', 'second':'jd_generated',
                                                             'shared':'role_pack'}}]
    assert optional_topics(rows) == {'first':'r2', 'second':'r2'}
    scope = {'policy':{'bonus_familiarity':VERSION, 'profile':'full', 'max_questions':3},
             'jd_coverage':rows, 'question_history':[], 'remaining_seconds':100}
    base = [{'id':'first-base', 'kind':'base', 'text':'现象题'}]
    assert available_questions(scope, 'first', 'Kubernetes', base) == []
    scope['remaining_seconds'] = 600
    [check] = available_questions(scope, 'first', 'Kubernetes', base)
    assert check['kind'] == 'familiarity' and check['requirement_id'] == 'r2'
    scope['current_question'] = {'id':'check-event', 'topic_id':'first', **check}
    scope['question_history'] = [scope['current_question']]
    scope['answer'] = {'question_id':'old-event', 'text':'我用过。'}
    assert available_questions(scope, 'first', 'Kubernetes', base) == []
    assert available_questions(scope, 'second', 'Kubernetes', base) == []
