"""Eight observation nodes of the Wiki/question-bank funnel (E2-A2, offline).

Each case is one candidate lineage: a question that may travel

    L1 authorized corpus -> L2 recall -> L3 admission -> L4 freeze -> L5 projection
    -> L6 read/direct consumption -> L7 published -> L8 complete source back-pointer

A case is de-duplicated by (run_id, process_id, stage, candidate_id) and counted at
the furthest node it reached, so a duplicated queue message or a re-read cannot
inflate a conversion rate. A drop is attributed to exactly one of seven reasons:

- normal: EXPECTED_FILTER, CAPACITY_LIMIT, POLICY_REJECT;
- fault:  FALSE_REJECT, SOURCE_STARVATION, TRACE_LOSS, UNEXPLAINED_DROP.

A legal bypass (the model does not call ``read_topics`` because the scope already
carries the question) is recorded as direct consumption, not as a loss. A case
that reaches L7 without L8 is TRACE_LOSS by rule, and a case that stops without a
reason is UNEXPLAINED_DROP.
"""
from collections import Counter, defaultdict

NODES = ('L1_authorized', 'L2_recalled', 'L3_admitted', 'L4_frozen', 'L5_projected',
         'L6_consumed', 'L7_published', 'L8_traceable')
NORMAL_REASONS = ('EXPECTED_FILTER', 'CAPACITY_LIMIT', 'POLICY_REJECT')
FAULT_REASONS = ('FALSE_REJECT', 'SOURCE_STARVATION', 'TRACE_LOSS', 'UNEXPLAINED_DROP')
REASONS = NORMAL_REASONS + FAULT_REASONS
PUBLISHED_INDEX = NODES.index('L7_published')


def normalize(event):
    """One funnel event: identity, the furthest node, an optional reason and relevance."""
    if event.get('node') not in NODES:
        raise ValueError('unknown_node')
    for key in ('run_id', 'process_id', 'stage', 'candidate_id'):
        if not str(event.get(key) or '').strip():
            raise ValueError(f'{key}_required')
    reason = event.get('loss_reason')
    if reason is not None and reason not in REASONS:
        raise ValueError('unknown_loss_reason')
    return {'run_id': event['run_id'], 'process_id': event['process_id'],
            'stage': event['stage'], 'candidate_id': event['candidate_id'],
            'topic_id': event.get('topic_id'),
            'furthest': NODES.index(event['node']), 'loss_reason': reason,
            'relevant': bool(event.get('relevant')), 'direct_consumption':
                bool(event.get('direct_consumption'))}


def deduplicate(events):
    """Keep the furthest progress per lineage; a repeat at an earlier node is dropped."""
    best = {}
    for raw in events:
        case = normalize(raw)
        key = (case['run_id'], case['process_id'], case['stage'], case['candidate_id'])
        current = best.get(key)
        if current is None or case['furthest'] > current['furthest']:
            best[key] = case
        elif case['furthest'] == current['furthest'] and case['loss_reason'] and not current['loss_reason']:
            best[key] = {**current, 'loss_reason': case['loss_reason']}
    return sorted(best.values(), key=lambda case: (
        case['run_id'], case['process_id'], case['stage'], case['candidate_id']))


def _stop_reason(case):
    if case['furthest'] >= PUBLISHED_INDEX:
        return case['loss_reason'] if case['furthest'] == PUBLISHED_INDEX else None
    return case['loss_reason'] or 'UNEXPLAINED_DROP'


def summarize(events):
    """Per-node conversion, reason attribution and the three yield metrics."""
    cases = deduplicate(events)
    reached = Counter()
    for case in cases:
        for index in range(case['furthest'] + 1):
            reached[NODES[index]] += 1
    reasons = Counter()
    for case in cases:
        if case['furthest'] < len(NODES) - 1:
            reasons[_stop_reason(case)] += 1
    # A published question without a traceable source is a fault, not a normal end.
    traced = sum(1 for case in cases if case['furthest'] >= len(NODES) - 1)
    published = reached['L7_published']
    if published > traced:
        reasons['TRACE_LOSS'] += published - traced
    conversion = {}
    for index, node in enumerate(NODES):
        if index == 0:
            conversion[node] = 1.0 if reached[node] else None
        else:
            previous = reached[NODES[index - 1]]
            conversion[node] = round(reached[node] / previous, 4) if previous else None
    consumed, published_count = reached['L6_consumed'], reached['L7_published']
    relevant_total = sum(1 for case in cases if case['relevant'])
    relevant_published = sum(1 for case in cases if case['relevant'] and case['furthest'] >= PUBLISHED_INDEX)
    return {
        'cases': len(cases),
        'reached': dict(reached),
        'conversion': conversion,
        'reasons': dict(reasons),
        'fault_reasons': {name: reasons[name] for name in FAULT_REASONS if reasons[name]},
        'tool_use_yield': round(published_count / consumed, 4) if consumed else None,
        'end_to_end_relevant_yield': round(relevant_published / relevant_total, 4) if relevant_total else None,
        'evidence_trace_completeness': round(traced / published_count, 4) if published_count else None,
    }


def same_topic_variants_survive(events):
    """Cross-stage dedup must not kill a same-topic, unasked Wiki variant."""
    cases = deduplicate(events)
    by_topic = defaultdict(set)
    for case in cases:
        if case['topic_id']:
            by_topic[case['topic_id']].add(case['candidate_id'])
    return {topic: len(ids) for topic, ids in by_topic.items()}
