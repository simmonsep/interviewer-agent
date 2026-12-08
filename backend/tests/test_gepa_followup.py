"""GEPA adapter boundary: seed vs candidate scores, hard failures, and a hard budget stop."""
from pathlib import Path

import pytest

pytest.importorskip('gepa')

from interview_agent.evaluation.followup_prompt import load  # noqa: E402
from interview_agent.evaluation.gepa_followup import (  # noqa: E402
    CANDIDATE, COMPONENT, FollowupGEPAAdapter, GepaBudgetStop,
)
from interview_agent.interviews.followup_prompts import INSTRUCTIONS  # noqa: E402
from interview_agent.interviews.followups import ADAPTIVE_VERSION  # noqa: E402


def adapter(**kwargs):
    manifest, cases, oracles = load(Path('benchmarks/followup-prompt-v0.1'))
    assert manifest['origin'] == 'synthetic_protocol'
    return FollowupGEPAAdapter(cases, oracles, **kwargs)


def test_seed_and_candidate_differ_only_on_adaptive_cases_and_invalid_quote_stays_zero():
    engine = adapter()
    seed = engine.evaluate(['D01', 'D02'], {COMPONENT: INSTRUCTIONS[ADAPTIVE_VERSION]})
    assert seed.scores == [0.4, 0.0]
    candidate = engine.evaluate(['D01', 'D02'], {COMPONENT: CANDIDATE}, capture_traces=True)
    assert candidate.scores == [1.0, 0.0]
    assert candidate.outputs[0]['result']['question']['source'] == 'answer_followup'
    assert candidate.outputs[1]['reason'] == 'hard:invalid_citation'
    records = engine.make_reflective_dataset({COMPONENT: CANDIDATE}, candidate, [COMPONENT])
    assert len(records[COMPONENT]) == 2
    assert records[COMPONENT][0]['score'] == 1.0


def test_metric_and_sdk_budgets_are_separate_hard_stops():
    metric = adapter(max_metric_calls=1)
    with pytest.raises(GepaBudgetStop, match='metric_budget_exhausted'):
        metric.evaluate(['D01', 'D02'], {COMPONENT: INSTRUCTIONS[ADAPTIVE_VERSION]})
    sdk = adapter(max_sdk_requests=1)
    with pytest.raises(GepaBudgetStop, match='sdk_request_budget_exhausted'):
        sdk.evaluate(['D01'], {COMPONENT: INSTRUCTIONS[ADAPTIVE_VERSION]})
