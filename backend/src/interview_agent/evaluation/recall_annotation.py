"""Three-level relevance annotation for the recall evaluation (E2-A1, offline).

A label is a claim about one (query, question) pair:

- ``relevance_grade`` 0 / 1 / 2 (not relevant / related / directly relevant);
- ``stage_eligible``: could the question be asked in this stage at all;
- ``constraint_compatible``: does it fit the JD's constraints (seniority, stack);
- ``false_premise``: the question assumes something the JD does not support.

The pooling exporter merges every arm's top-N into one de-duplicated, shuffled
list so annotators never see which arm found a question. Weighted Cohen's kappa
on the ordinal grades measures agreement beyond chance (linear weights).

No source text of a third party is stored here: a pool entry keeps the question
id, the arms that returned it and the rank each arm gave it.
"""
import random
from hashlib import sha256

GRADES = (0, 1, 2)
WEIGHTING = 'linear'


def validate_label(record):
    """Return the cleaned label or raise ValueError with a stable code."""
    grade = record.get('relevance_grade')
    if grade not in GRADES:
        raise ValueError('invalid_relevance_grade')
    for key in ('query_id', 'question_id', 'annotator'):
        if not str(record.get(key) or '').strip():
            raise ValueError(f'{key}_required')
    cleaned = {'query_id': record['query_id'], 'question_id': record['question_id'],
               'annotator': record['annotator'], 'relevance_grade': grade,
               'stage_eligible': bool(record.get('stage_eligible')),
               'constraint_compatible': bool(record.get('constraint_compatible')),
               'false_premise': bool(record.get('false_premise'))}
    if cleaned['false_premise'] and cleaned['relevance_grade'] == 2:
        # A false premise cannot be a directly relevant question.
        raise ValueError('false_premise_cannot_be_grade_2')
    return cleaned


def pool(arm_results, *, top=15, seed=20261217):
    """Union of each arm's top-N, de-duplicated and shuffled.

    ``arm_results`` maps an arm name to an ordered list of question ids. Each entry
    records the arms that returned it and their ranks - never the arm order of the
    pooled list itself.
    """
    if not arm_results:
        raise ValueError('no_arm_results')
    merged = {}
    for arm, ranked in arm_results.items():
        for rank, question_id in enumerate(ranked[:top], 1):
            entry = merged.setdefault(question_id, {'question_id': question_id,
                                                    'found_by': {}, 'best_rank': rank})
            entry['found_by'][arm] = rank
            entry['best_rank'] = min(entry['best_rank'], rank)
    items = sorted(merged.values(), key=lambda item: item['question_id'])
    random.Random(seed).shuffle(items)
    return items


def _pairs(first, second):
    left = {(row['query_id'], row['question_id']): row['relevance_grade'] for row in first}
    right = {(row['query_id'], row['question_id']): row['relevance_grade'] for row in second}
    shared = sorted(set(left) & set(right))
    if not shared:
        raise ValueError('no_shared_annotations')
    return [(left[key], right[key]) for key in shared]


def weighted_kappa(first, second, *, grades=GRADES, weighting=WEIGHTING):
    """Linear weighted Cohen's kappa on the ordinal grades (0..2)."""
    pairs = _pairs(first, second)
    span = max(grades) - min(grades)
    if span <= 0:
        raise ValueError('need_at_least_two_grades')
    observed = sum(1 - abs(a - b) / span for a, b in pairs) / len(pairs)
    left_counts, right_counts = {}, {}
    for a, b in pairs:
        left_counts[a] = left_counts.get(a, 0) + 1
        right_counts[b] = right_counts.get(b, 0) + 1
    expected = 0.0
    for a, count_a in left_counts.items():
        for b, count_b in right_counts.items():
            expected += (1 - abs(a - b) / span) * (count_a / len(pairs)) * (count_b / len(pairs))
    if expected >= 1:
        return 1.0
    return round((observed - expected) / (1 - expected), 4)


def digest(payload):
    """Content hash used by the manifest."""
    import json
    return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
