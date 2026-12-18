"""Admission: the real model may not re-ask a main question from an earlier stage."""
import pytest

from interview_agent.interviews.contracts import Decision, validate_decision
from test_interview_agent import scope


def staged():
    s = scope()
    s['stage'] = {'stage_id': 's-2', 'process_id': 'p-1', 'history_policy': 'continuous',
                  'assessment_type': 'technical_depth', 'policy': {'focus': ['depth']}}
    s['prior_questions'] = [{'question_id': 'java-concurrency-base', 'topic_id': 'java-concurrency',
                             'text': s['pack']['topics']['java-concurrency']['base']}]
    return s


def test_a_main_question_already_asked_in_an_earlier_stage_is_refused():
    s = staged()
    decision = Decision(action='ask_question', topic_id='java-concurrency',
                        question_id='java-concurrency-base')
    with pytest.raises(ValueError, match='question_already_asked_in_process'):
        validate_decision(s, decision)
    # Another topic stays available (the process record does not ban everything).
    validate_decision(s, Decision(action='ask_question', topic_id='sql-isolation',
                                  question_id='sql-isolation-base'))


def test_an_independent_stage_has_no_prior_questions_to_refuse():
    s = scope()
    s['stage'] = {'stage_id': 's-1', 'process_id': 'p-1', 'history_policy': 'independent',
                  'assessment_type': 'technical_depth', 'policy': {'focus': []}}
    s['prior_questions'] = []
    validate_decision(s, Decision(action='ask_question', topic_id='java-concurrency',
                                  question_id='java-concurrency-base'))
