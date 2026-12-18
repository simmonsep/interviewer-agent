"""Item 1: the unified record keeps the evidence a reviewer needs, and only that."""
from interview_agent.evaluation.live_record import (
    DEPARTMENT_LABEL, INFERENCE_LABEL, JOB_TEXT_LABEL, PUBLIC_LABEL, SCHEMA, SIMULATED_LABEL,
    business_facts, fact_counts, handoff_records, jd_summary, ledger_summary,
    observation_records,
)

OBSERVATIONS = [
    {'answer_id': 'a-1', 'payload': {'label': 'needs_probe', 'answer_quote': '原答',
                                    'evidence_quote': '证据', 'evidence_id': 'e-1',
                                    'evidence_source': {'id': 's-1'}, 'assisted': False},
     'correction': None},
    {'answer_id': 'a-1', 'payload': {'label': 'needs_probe', 'answer_quote': '原答2',
                                    'evidence_quote': '证据2', 'evidence_id': 'e-2',
                                    'evidence_source': {'id': 's-2'}, 'assisted': False},
     'correction': '已撤回'},
    {'answer_id': 'a-2', 'payload': {'label': 'inconclusive'}, 'correction': None},
]


def test_observation_records_keep_quotes_and_mark_retracted():
    rows = observation_records(OBSERVATIONS, 'a-1')
    assert len(rows) == 2
    assert rows[0]['answer_quote'] == '原答' and rows[0]['evidence_quote'] == '证据'
    assert rows[0]['source_id'] == 's-1' and rows[0]['retracted'] is False
    assert rows[1]['retracted'] is True
    assert all(row['label'] for row in rows)


def test_observation_records_accept_tuple_rows():
    rows = observation_records([('id-1', 'a-9', {'label': 'supported_in_this_answer'}, None)], 'a-9')
    assert rows == [{'label': 'supported_in_this_answer', 'answer_quote': None,
                     'evidence_quote': None, 'evidence_id': None, 'source_id': None,
                     'retracted': False, 'assisted': False}]


def test_independent_stage_exports_no_handoff():
    assert handoff_records([]) == []
    assert handoff_records(None) == []
    assert handoff_records([{'id': 'o-1', 'summary': 's', 'answer_quote': 'q', 'topic_id': 't'}])[0]['id'] == 'o-1'


def test_arm_a_has_no_external_facts_and_bd_is_a_strict_superset():
    """The inversion: A was reported with 4 business facts, B/D with 2.

    A only knows the JD, so its external fact count must be 0; its simulated
    conditions are not facts. B/D must contain every A fact and add the verified
    business-profile ones (a strict superset), never fewer.
    """
    jd = {'id': 'jd-1', 'source_kind': 'job_snapshot', 'statement': '岗位原文'}
    arm_a = {'facts': [jd], 'simulated': ['模拟 1', '模拟 2', '模拟 3']}
    arm_b = {'facts': [jd, {'id': 'src-1', 'source_kind': 'public_source',
                            'scope': 'department'}], 'simulated': []}
    a_items, b_items = business_facts(arm_a), business_facts(arm_b)
    assert fact_counts(a_items)['external'] == 0
    assert fact_counts(b_items)['external'] == 1
    a_facts = {item['id'] for item in a_items if item['kind'] in ('jd', 'external')}
    b_facts = {item['id'] for item in b_items if item['kind'] in ('jd', 'external')}
    assert a_facts < b_facts, (a_facts, b_facts)
    assert fact_counts(a_items)['simulated'] == 3


def test_business_facts_mark_a_withdrawn_source():
    profile = {'facts': [{'id': 'f-1', 'source_row_id': 'row-1'},
                         {'id': 'f-2', 'source_row_id': 'row-2'}]}
    items = business_facts(profile, withdrawn={'row-1'})
    assert items[0]['retracted'] is True
    assert items[1]['retracted'] is False
    # Without the withdrawn set nothing is retracted (old frozen profiles have no row ids).
    assert all(item['retracted'] is False for item in business_facts(profile))


def test_business_facts_are_labelled_public_inference_simulated():
    labels = [item['label'] for item in business_facts({
        'facts': [{'id': 'f-1'}],
        'inferences': [{'statement': '推断', 'basis': ['f-1']}],
        'simulated': [{'statement': '模拟', 'basis': ['f-1']}]})]
    assert labels == [PUBLIC_LABEL, INFERENCE_LABEL, SIMULATED_LABEL]
    scoped = [item['label'] for item in business_facts({'facts': [
        {'id': 'jd-1', 'source_kind': 'job_snapshot'},
        {'id': 'f-2', 'scope': 'department'}]})]
    assert scoped == [JOB_TEXT_LABEL, DEPARTMENT_LABEL]


def test_jd_summary_has_the_denominator():
    plan = {'jd_coverage': [
        {'id': 'r1', 'importance': 'core', 'asked_count': 1},
        {'id': 'r2', 'importance': 'core', 'asked_count': 0},
        {'id': 'r3', 'importance': 'optional', 'asked_count': 0, 'planned_sources': ['x']}]}
    assert jd_summary(plan) == {'requirement_ids': ['r1', 'r2', 'r3'], 'core_total': 2,
                               'core_asked': 1, 'all_total': 3, 'planned_sources': 1,
                               'source': 'plan'}


def test_the_jd_list_is_extracted_read_only_when_the_plan_has_no_coverage():
    from interview_agent.interviews.catalog import pack
    text = '岗位职责\n开发 FastAPI 接口。\n任职要求\n熟悉 PostgreSQL 事务。'
    summary = jd_summary({}, target_text=text, topics=pack('java-backend')['topics'])
    assert summary['source'] == 'static_extraction'
    assert summary['requirement_ids'] and summary['core_total'] >= 1
    # Without the text nothing is invented.
    assert jd_summary({})['requirement_ids'] == []


def test_ledger_summary_states():
    assert ledger_summary([]) == {'http_attempts': 0, 'cost_nano': 0, 'usage_status': 'none'}
    known = [{'state': 'KNOWN', 'accounted_nano': 10}, {'state': 'KNOWN', 'accounted_nano': 5}]
    assert ledger_summary(known) == {'http_attempts': 2, 'cost_nano': 15, 'usage_status': 'known'}
    assert ledger_summary([{'state': 'UNKNOWN', 'accounted_nano': None}])['usage_status'] == 'unknown'
    assert ledger_summary([{'state': 'RESERVED', 'accounted_nano': None}])['usage_status'] == 'reserved'


def test_schema_is_versioned():
    assert SCHEMA == 'live-record-v2'
