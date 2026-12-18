"""The live-answer matching cases the review order asks for."""
from pathlib import Path

from interview_agent.evaluation.live_answers import (
    load_answers, match, question_role, repeated_answers, template_for,
)

ROOT = Path(__file__).resolve().parents[2]
ANSWERS = load_answers(ROOT / 'fixtures/evaluation/controlled-answers.json')


def test_two_different_questions_on_the_same_topic():
    # Same topic, different variants: a matching text and a different text are distinguished.
    assert template_for('agent-tools', 'main', ANSWERS) == ANSWERS['agent-tools']['main']
    assert match('agent-tools', 'main', ANSWERS['agent-tools']['main'], ANSWERS) == 'matched'
    other = '这个回答没有提到参数校验之外的其他检查。'
    assert match('agent-tools', 'main', other, ANSWERS) == 'mismatch'


def test_a_generated_question_without_a_template_is_missing_not_guessed():
    assert match('g-3814dd0b-base', 'main', '任何回答', ANSWERS) == 'missing_template'
    assert template_for('g-3814dd0b-base', 'main', ANSWERS) is None


def test_a_verbatim_repeated_answer_is_recorded():
    rows = [
        {'answer_event': 'a-1', 'question_id': 'agent-tools-base', 'answer_text': '同一段回答'},
        {'answer_event': 'a-2', 'question_id': 'agent-tools-probe', 'answer_text': '同一段回答'},
        {'answer_event': 'a-3', 'question_id': 'hr-motivation-base', 'answer_text': '另一段回答'},
    ]
    assert repeated_answers(rows) == [
        {'answer_event': 'a-2', 'same_as': 'a-1', 'question_id': 'agent-tools-probe'}]


def test_question_roles_are_structural():
    assert question_role('base') == 'main'
    assert question_role(None) == 'main'
    assert question_role('probe') == 'followup'
    assert question_role('adaptive') == 'followup'
    assert question_role('retest') == 'retest'


def test_the_business_answers_are_not_a_refund_template():
    for topic in ('biz-priority', 'biz-tradeoff', 'biz-metric'):
        text = ANSWERS[topic]['main']
        assert '退款' not in text and '误退' not in text, (topic, text)


def test_a_variant_without_text_is_missing():
    assert match('agent-tools', 'not-a-variant', 'x', ANSWERS) == 'missing_template'
