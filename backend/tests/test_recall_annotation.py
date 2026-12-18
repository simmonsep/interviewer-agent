"""E2-A1 annotation framework: 3-grade labels, pooling and weighted kappa."""
import pytest

from interview_agent.evaluation.recall_annotation import (
    digest, pool, validate_label, weighted_kappa,
)


def label(grade=2, **overrides):
    value = {'query_id': 'q-1', 'question_id': 't-1', 'annotator': 'a-1',
             'relevance_grade': grade, 'stage_eligible': True,
             'constraint_compatible': True, 'false_premise': False}
    return value | overrides


def test_a_label_is_validated_and_cleaned():
    cleaned = validate_label({**label(), 'extra': 'dropped'})
    assert set(cleaned) == {'query_id', 'question_id', 'annotator', 'relevance_grade',
                            'stage_eligible', 'constraint_compatible', 'false_premise'}
    assert cleaned['relevance_grade'] == 2
    with pytest.raises(ValueError, match='invalid_relevance_grade'):
        validate_label(label(grade=3))
    with pytest.raises(ValueError, match='annotator_required'):
        validate_label(label(annotator=' '))
    with pytest.raises(ValueError, match='false_premise_cannot_be_grade_2'):
        validate_label(label(grade=2, false_premise=True))


def test_pooling_merges_top_n_without_showing_the_arms():
    arms = {'R0': ['t-3', 't-1'], 'R4A': ['t-1', 't-2'], 'R2': ['t-4']}
    pooled = pool(arms, top=2, seed=7)
    assert {item['question_id'] for item in pooled} == {'t-1', 't-2', 't-3', 't-4'}
    entry = next(item for item in pooled if item['question_id'] == 't-1')
    assert entry['found_by'] == {'R0': 2, 'R4A': 1} and entry['best_rank'] == 1
    # Deterministic per seed, and the order is not the arm order.
    assert pool(arms, top=2, seed=7) == pooled
    cut = pool({'R0': ['t-1'], 'R1': ['t-2', 't-3']}, top=1, seed=7)
    assert {item['question_id'] for item in cut} == {'t-1', 't-2'}


def test_weighted_kappa_rewards_agreement():
    first = [label(grade=grade, question_id=f't-{index}')
             for index, grade in enumerate([2, 2, 1, 0, 1, 2])]
    assert weighted_kappa(first, first) == 1.0
    second = [label(grade=grade, question_id=f't-{index}')
              for index, grade in enumerate([2, 1, 1, 0, 0, 2])]
    partial = weighted_kappa(first, second)
    opposite = [label(grade=2 - item['relevance_grade'], question_id=item['question_id'])
                for item in first]
    assert 0 < partial < 1
    assert weighted_kappa(first, opposite) < partial
    with pytest.raises(ValueError, match='no_shared_annotations'):
        weighted_kappa(first, [label(question_id='other')])


def test_the_digest_is_stable_and_content_sensitive():
    value = {'a': 1, 'b': ['x']}
    assert digest(value) == digest({'b': ['x'], 'a': 1})
    assert digest(value) != digest({'a': 1, 'b': ['y']})
