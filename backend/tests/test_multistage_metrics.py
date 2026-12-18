"""Node 5 metrics: each is deterministic over stored rows, so arms are comparable."""
from interview_agent.evaluation.multistage_metrics import (
    duplicate_questions, evidence_grounding, handoff_entries, jd_coverage, stage_fit, summarize,
)


def events(*ids, kind='question'):
    return [{'kind': kind, 'payload': {'question_id': value}} for value in ids]


def test_jd_coverage_counts_only_core_and_reports_its_denominator():
    report = {'jd_coverage': [
        {'id': 'r1', 'importance': 'core', 'asked_count': 2},
        {'id': 'r2', 'importance': 'core', 'asked_count': 0},
        {'id': 'r3', 'importance': 'optional', 'asked_count': 1}]}
    assert jd_coverage(report) == {'core_asked': 1, 'core_total': 2, 'jd_rate': 0.5}
    assert jd_coverage({}) == {'core_asked': 0, 'core_total': 0, 'jd_rate': None}


def test_duplicate_questions_is_about_the_asked_ids_not_the_text():
    assert duplicate_questions(events('a', 'b', 'a', 'c', 'a')) == {
        'questions': 5, 'unique': 3, 'repeats': 2}
    assert duplicate_questions([]) == {'questions': 0, 'unique': 0, 'repeats': 0}


def test_evidence_grounding_requires_a_stored_evidence_id():
    report = {'observations': [{'id': 'o1', 'evidence_id': 'e1'},
                               {'id': 'o2', 'evidence_id': None},
                               {'id': 'o3'}]}
    assert evidence_grounding(report) == {'observations': 3, 'cited': 1, 'grounding_rate': 0.333}


def test_stage_fit_separates_hr_from_technical_stages():
    assert stage_fit({'focus_topic_ids': ['hr-motivation', 'hr-growth']}, 'hr')['ok'] is True
    assert stage_fit({'focus_topic_ids': ['hr-motivation', 'java-concurrency']}, 'hr')['ok'] is False
    assert stage_fit({'focus_topic_ids': ['java-concurrency']}, 'technical_depth')['ok'] is True
    assert stage_fit({'focus_topic_ids': ['hr-motivation']}, 'technical_depth')['ok'] is False


def test_handoff_entries_counts_what_the_planner_received():
    assert handoff_entries({})['entries'] == 0
    assert handoff_entries({'stage_handoff': [{'topic_id': 'x'}, {'topic_id': 'y'}]})['entries'] == 2


def test_summarize_averages_each_numeric_metric_per_arm():
    rows = [{'metrics': {'jd_rate': 0.5, 'repeats': 0}},
            {'metrics': {'jd_rate': 1.0, 'repeats': 4}}]
    assert summarize(rows) == {'jd_rate': {'n': 2, 'mean': 0.75}, 'repeats': {'n': 2, 'mean': 2.0}}
