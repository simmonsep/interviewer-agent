import pytest

from interview_agent.evaluation.jd_funnel import assess


def evidence():
    case = {'id': 'example', 'source_url': 'https://example.test/job', 'core': ['core'],
            'labels': {'a': {'kind': 'relevant'}, 'b': {'kind': 'relevant'}},
            'question_coverage': {'Follow-up': ['core']}}
    receipt = {'mode': 'general', 'topic_to_item': {'topic-a': 'a', 'topic-b': 'b'},
               'stages': {'retrieved': ['a', 'a'], 'planner_seen': ['a'], 'frozen': ['a', 'b'],
                          'displayed': ['a'], 'read': ['a'], 'asked': []},
               'session': {'id': 'session', 'events': [], 'report': {}}}
    return case, receipt


def test_retrieval_miss_is_distinct_from_a_read_candidate_not_asked():
    case, receipt = evidence()
    row = assess(case, receipt)
    assert row['recall_at_k'] == {'numerator': 1, 'denominator': 2, 'value': .5}
    assert row['gaps'] == {'a': 'read_not_asked', 'b': 'not_retrieved'}


def test_events_are_the_source_of_adoption_and_substantive_coverage():
    case, receipt = evidence()
    event = {'id': 'one', 'kind': 'question', 'payload': {'topic_id': 'topic-a', 'text': 'Follow-up',
                                                        'kind': 'familiarity', 'source': 'private_bank'}}
    receipt['session']['events'] = [event]
    with pytest.raises(ValueError, match='jd_funnel_asked_trace_mismatch'):
        assess(case, receipt)
    receipt['stages']['asked'] = ['a']
    assert assess(case, receipt)['core_coverage']['value'] == 0
    event['payload']['kind'] = 'base'
    assert assess(case, receipt)['core_coverage']['value'] == 1
    receipt['session']['events'].append(event)
    with pytest.raises(ValueError, match='jd_funnel_duplicate_event'):
        assess(case, receipt)


def test_no_relevant_corpus_preserves_missing_stage_and_flags_bad_adoption():
    case, receipt = evidence()
    case['labels'] = {'a': {'kind': 'related'}, 'b': {'kind': 'irrelevant'}}
    receipt['stages']['planner_seen'] = None
    receipt['stages']['asked'] = ['a']
    receipt['session']['events'] = [
        {'id': 'question', 'kind': 'question', 'payload': {'topic_id': 'topic-a', 'text': 'Follow-up',
                                                        'kind': 'base', 'source': 'private_bank'}},
    ]
    row = assess(case, receipt)
    assert row['stages_hit']['planner_seen'] is None
    assert row['recall_at_k'] == {'numerator': 0, 'denominator': 0, 'value': None}
    assert row['fixed_corpus_asked']['value'] == 0 and row['no_relevant_candidate_fallback'] is False


def test_cross_session_and_outside_corpus_evidence_is_rejected():
    case, receipt = evidence()
    receipt['session']['events'] = [{'id': 'other', 'session_id': 'another-session', 'kind': 'answer'}]
    with pytest.raises(ValueError, match='jd_funnel_cross_session_event'):
        assess(case, receipt)
    receipt['stages']['read'].append('foreign-item')
    with pytest.raises(ValueError, match='jd_funnel_candidate_outside_corpus'):
        assess(case, receipt)
