import asyncio
import json
from pathlib import Path

import pytest

pytest.importorskip('gepa')

from interview_agent.api.__main__ import selector_loop  # noqa: E402
from interview_agent.evaluation.followup_interface import compare  # noqa: E402
from interview_agent.evaluation.followup_prompt import load, scope_for  # noqa: E402
from interview_agent.interviews.context import (  # noqa: E402
    compact_scope_message, compile_interview_context, current_topic_view,
)
from interview_agent.interviews.followups import decision_choices  # noqa: E402


def fixture(identity):
    _, cases, oracles = load(Path('benchmarks/followup-prompt-v0.1'))
    return next(case for case in cases if case['id'] == identity), oracles[identity]


def test_projection_is_the_only_wire_change_and_quotes_are_turn_local():
    case, oracle = fixture('D01')
    case = {**case, 'answer': case['answer'] + '但是尚未核对审批保存的版本。'}
    row = asyncio.run(compare(case, oracle), loop_factory=selector_loop)
    assert row['same_other_wire']
    actions = {choice['kind']: choice for choice in row['choices']}
    assert set(actions) == {'registered_followup', 'answer_followup', 'switch_topic'}
    assert actions['registered_followup']['question_id'] == 'replay-prefix-probe'
    assert actions['answer_followup']['clue_quotes'] == ['但是尚未核对审批保存的版本']
    assert actions['switch_topic']['topics_to_read']
    assert 'replay-prefix' not in {topic['id'] for topic in actions['switch_topic']['topics_to_read']}
    assert row['baseline']['question'] == row['experimental']['question']
    assert row['baseline_bytes'] < row['experimental_bytes'] <= 32768


def test_projection_keeps_server_fallback_and_is_absent_at_question_limit():
    case, oracle = fixture('D02')
    row = asyncio.run(compare(case, oracle), loop_factory=selector_loop)
    for key in ('baseline', 'experimental'):
        assert any(entry.get('adaptive_reason') == 'quote_not_verbatim' for entry in row[key]['tool_trace'])
    case, oracle = fixture('D03')
    finish = asyncio.run(compare(case, oracle), loop_factory=selector_loop)
    assert finish['choices'] is None
    assert finish['experimental']['action'] == 'finish'


def test_over_budget_rebuild_removes_optional_choices_before_answer():
    case, _ = fixture('D01')
    scope = scope_for(case)
    view = compile_interview_context(scope)
    view['current_topic'] = current_topic_view(scope)
    view['topics'] = [{'id': key, 'title': value['title']} for key, value in scope['pack']['topics'].items()]
    comparison = view['current_topic']['followup_comparison']
    comparison['choices'] = decision_choices(scope, comparison, view)
    compact = json.loads(compact_scope_message(json.dumps(view, ensure_ascii=False), 50))
    assert 'choices' not in compact['current_topic']['followup_comparison']
    assert compact['answer'] == view['answer']
    assert 'budget.followup_choices' in compact['model_view_truncation']
