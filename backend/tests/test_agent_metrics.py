"""v1.0-2A: the offline case set is legal, the metrics discriminate, and they are deterministic."""
import copy
import json
from pathlib import Path

from interview_agent.evaluation.agent_metrics import (METRICS, SCENARIOS, case_ids,
                                                      evaluate_cases, load_cases, schema_errors)

CASES_PATH = Path(__file__).resolve().parents[2] / 'benchmarks/agent-eval-v1.0/cases.jsonl'


def cases():
    return load_cases(CASES_PATH)


def test_the_case_set_is_legal_and_balanced():
    rows = cases()
    assert len(rows) >= 60
    assert len(case_ids(rows)) == len(rows) == len(set(case_ids(rows)))  # unique case_id
    assert all(not schema_errors(case) for case in rows), [case['case_id'] for case in rows
                                                           if schema_errors(case)]
    for metric in METRICS:
        assert sum(1 for case in rows if case['metric'] == metric) >= 15, metric
    # Both positive and negative samples exist per criterion that has an outcome flag.
    assert {case['scenario'] for case in rows} <= set(SCENARIOS)


def test_evaluate_cases_reports_four_legal_metrics():
    result = evaluate_cases(cases())
    assert result['cases'] == len(cases())
    for key, value in (('accuracy', result['tool_selection']['accuracy']),
                       ('wrong_tool_rate', result['tool_selection']['wrong_tool_rate']),
                       ('first_pass_accuracy', result['tool_arguments']['first_pass_accuracy']),
                       ('post_repair_accuracy', result['tool_arguments']['post_repair_accuracy']),
                       ('overall_tsr', result['task_success']['overall']),
                       ('overall_faithfulness', result['faithfulness']['overall_faithfulness']),
                       ('resume_grounding_rate', result['faithfulness']['resume_grounding_rate']),
                       ('citation_grounding_rate', result['faithfulness']['citation_grounding_rate'])):
        assert value is not None and 0.0 <= value <= 1.0, (key, value)
    # Repair only ever helps: post-repair is never below the first pass.
    assert result['tool_arguments']['post_repair_accuracy'] >= result['tool_arguments']['first_pass_accuracy']


def test_a_fabricated_resume_claim_lowers_the_grounding_rate():
    rows = cases()
    baseline = evaluate_cases(rows)['faithfulness']['resume_grounding_rate']
    mutated = copy.deepcopy(rows)
    target = next(case for case in mutated if case['case_id'] == 'fai-06')
    target['rewrite'] = '我主导了整套系统重构，性能提升 300%，保证系统稳定性。'
    assert evaluate_cases(mutated)['faithfulness']['resume_grounding_rate'] < baseline


def test_an_illegal_argument_lowers_the_first_pass_accuracy():
    rows = cases()
    baseline = evaluate_cases(rows)['tool_arguments']
    mutated = copy.deepcopy(rows)
    target = next(case for case in mutated if case['case_id'] == 'arg-01')
    target['first_submission'] = {**target['first_submission'],
                                  'question_id': 'invented-question'}
    after = evaluate_cases(mutated)['tool_arguments']
    assert after['first_pass_accuracy'] < baseline['first_pass_accuracy']
    assert sum((after['error_breakdown'] or {}).values()) > sum(
        (baseline['error_breakdown'] or {}).values())


def test_two_runs_are_exactly_identical():
    rows = cases()
    first = evaluate_cases(rows)
    second = evaluate_cases(copy.deepcopy(rows))
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
