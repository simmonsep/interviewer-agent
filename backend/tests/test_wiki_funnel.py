"""E2-A2 eight-node funnel: lineage dedup, seven reasons and the yield metrics."""
import pytest

from interview_agent.evaluation.wiki_funnel import (
    FAULT_REASONS, NODES, deduplicate, normalize, same_topic_variants_survive, summarize,
)


def event(candidate, node, reason=None, *, stage='tech-1', run='run-1', process='proc-1',
          topic='sql-isolation', relevant=True, direct=False):
    return {'run_id': run, 'process_id': process, 'stage': stage, 'candidate_id': candidate,
            'node': node, 'loss_reason': reason, 'topic_id': topic, 'relevant': relevant,
            'direct_consumption': direct}


def test_events_are_validated():
    with pytest.raises(ValueError, match='unknown_node'):
        normalize(event('c-1', 'L9_nowhere'))
    with pytest.raises(ValueError, match='candidate_id_required'):
        normalize({**event('c-1', 'L2_recalled'), 'candidate_id': ''})
    with pytest.raises(ValueError, match='unknown_loss_reason'):
        normalize(event('c-1', 'L2_recalled', 'MADE_UP'))


def test_the_same_lineage_is_counted_once_at_its_furthest_node():
    events = [event('c-1', 'L3_admitted'), event('c-1', 'L2_recalled'),
              event('c-1', 'L5_projected')]
    cases = deduplicate(events)
    assert len(cases) == 1 and cases[0]['furthest'] == NODES.index('L5_projected')


def test_a_normal_reason_and_a_fault_are_attributed_separately():
    events = [event('c-1', 'L2_recalled', 'EXPECTED_FILTER'),
              event('c-2', 'L3_admitted', 'FALSE_REJECT'),
              event('c-3', 'L1_authorized')]
    result = summarize(events)
    assert result['reasons'] == {'EXPECTED_FILTER': 1, 'FALSE_REJECT': 1, 'UNEXPLAINED_DROP': 1}
    assert result['fault_reasons'] == {'FALSE_REJECT': 1, 'UNEXPLAINED_DROP': 1}


def test_a_published_question_without_a_source_pointer_is_trace_loss():
    events = [event('c-1', 'L7_published'), event('c-2', 'L7_published'),
              event('c-2', 'L8_traceable')]
    result = summarize(events)
    assert result['reached']['L7_published'] == 2
    assert result['fault_reasons']['TRACE_LOSS'] == 1
    assert result['evidence_trace_completeness'] == 0.5


def test_direct_consumption_is_not_a_loss():
    events = [event('c-1', 'L5_projected'), event('c-1', 'L6_consumed', direct=True),
              event('c-1', 'L7_published'), event('c-1', 'L8_traceable')]
    result = summarize(events)
    assert result['reasons'] == {}
    assert result['tool_use_yield'] == 1.0
    assert result['conversion']['L6_consumed'] == 1.0


def test_the_yield_metrics_have_their_denominators():
    events = [event('c-1', 'L7_published'), event('c-1', 'L8_traceable'),
              event('c-2', 'L6_consumed'), event('c-2', 'L7_published', relevant=False),
              event('c-2', 'L8_traceable')]
    result = summarize(events)
    assert result['tool_use_yield'] == 1.0          # 2 published / 2 consumed
    assert result['end_to_end_relevant_yield'] == 1.0  # 1 relevant published / 1 relevant
    assert result['evidence_trace_completeness'] == 1.0


def test_a_same_topic_variant_is_not_killed_by_dedup():
    events = [event('wiki-v1', 'L7_published', stage='tech-1'),
              event('wiki-v2', 'L7_published', stage='tech-2')]
    assert same_topic_variants_survive(events) == {'sql-isolation': 2}
