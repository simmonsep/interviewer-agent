from pathlib import Path

import pytest

pytest.importorskip('gepa')

from interview_agent.billing.ledger import BillingUnavailable  # noqa: E402
from interview_agent.evaluation.followup_prompt import load  # noqa: E402
from interview_agent.evaluation.gepa_followup import COMPONENT  # noqa: E402
from interview_agent.evaluation.gepa_paired import (  # noqa: E402
    BASELINE, INVALID_QUOTE_CONTROL, PROPOSED, PairedFollowupGEPAAdapter,
)


def adapter(**kwargs):
    _, cases, oracles = load(Path('benchmarks/followup-prompt-v0.1'))
    return PairedFollowupGEPAAdapter(cases, oracles, **kwargs)


def test_compare_uses_actual_questions_same_prefix_and_skips_held_out_cases():
    engine = adapter()
    candidate = engine.evaluate(['D01', 'D03', 'V02'], {COMPONENT: PROPOSED}, capture_traces=True)
    assert candidate.scores == [1.0, 0.5, 0.5]
    win = candidate.outputs[0]
    assert win['status'] == 'win'
    assert win['baseline']['first_wire_sha256'] == win['candidate']['first_wire_sha256']
    assert win['baseline']['question']['text'] != win['candidate']['question']['text']
    assert [order['choice'] for order in win['comparison']['orders']] == [1, 1]
    assert engine.judge_requests == 2
    records = engine.make_reflective_dataset({COMPONENT: PROPOSED}, candidate, [COMPONENT])[COMPONENT]
    assert len(records) == 1
    assert records[0]['Generated Outputs']['candidate'] == win['candidate']['question']
    with pytest.raises(KeyError):
        engine.evaluate(['H01'], {COMPONENT: PROPOSED})


def test_hard_fallback_never_enters_judge_even_if_finished_question_is_legal():
    engine = adapter()
    result = engine.evaluate(['D02'], {COMPONENT: INVALID_QUOTE_CONTROL}, capture_traces=True)
    [row] = result.outputs
    assert row['status'] == 'hard_reject' and row['score'] == 0
    assert row['candidate_hard'] == ['quote_not_verbatim']
    assert row['candidate']['question']['text'] == row['baseline']['question']['text']
    assert engine.judge_requests == 0


def test_order_sensitive_results_are_recorded_but_excluded_from_feedback():
    async def always_a(inputs, _oracle, admit):
        responses = []
        for task in inputs['tasks']:
            admit()
            responses.append({'id': task['id'], 'preference': 'A', 'reason': 'fixture'})
        return responses

    engine = adapter(judge=always_a)
    result = engine.evaluate(['D01'], {COMPONENT: PROPOSED}, capture_traces=True)
    assert result.scores == [0.0]
    assert result.outputs[0]['status'] == 'order_sensitive'
    assert engine.make_reflective_dataset({}, result, [COMPONENT]) == {COMPONENT: []}


def test_shared_budget_rejects_second_order_before_outbound_sdk():
    engine = adapter(max_sdk_requests=3)
    with pytest.raises(BillingUnavailable, match='sdk_request_budget_exhausted'):
        engine.evaluate(['D01'], {COMPONENT: PROPOSED})
    assert engine.sdk_requests == 2
    assert engine.judge_requests == 1
