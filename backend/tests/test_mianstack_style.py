"""Node 1-2: annotation schema and deterministic aggregation on synthetic fixtures."""
import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from interview_agent.evaluation.mianstack_profile import aggregate, canonical
from interview_agent.evaluation.mianstack_schema import validate


def record(session_id='s-1', dedup='post-1', round_name='', completeness='full',
           order='confirmed', job='ai-application', recruitment='intern',
           styles=('basics',), relations=('main',)):
    turns = []
    for index, (style, relation) in enumerate(zip(styles, relations)):
        turns.append({'turn': index, 'content_category': ['technical_knowledge'],
                      'question_style': {'primary': style},
                      'turn_relation': {'relation': relation,
                                        **({'after_turn': index - 1,
                                            'trigger': 'answer_evidence'}
                                           if relation == 'followup' else {})},
                      'annotation_evidence': {'locator': f'turn {index + 1}',
                                              'author_question': f'Q{index + 1}'}})
    return {'session_id': session_id,
            'source': {'entry_id': 'mj-1', 'read_url': 'https://example.invalid/1',
                       'original_url': 'https://example.invalid/o1',
                       'collected_at': '2026-12-16', 'dedup_id': dedup},
            'session': {'job': job, 'round': round_name, 'recruitment_type': recruitment,
                        'completeness': completeness, 'question_order': order},
            'turns': turns}


def test_schema_keeps_claims_honest():
    assert validate(record()).turns[0].question_style.primary == 'basics'
    with pytest.raises(ValidationError, match='partial_session_cannot_claim_confirmed_order'):
        validate(record(completeness='partial', order='confirmed'))
    broken = record(styles=('basics', 'implementation'), relations=('main', 'followup'))
    broken['turns'][1]['turn_relation']['after_turn'] = None
    with pytest.raises(ValidationError, match='followup_requires_after_turn'):
        validate(broken)
    unknown_parent = record(styles=('basics', 'implementation'), relations=('main', 'followup'))
    unknown_parent['turns'][1]['turn_relation']['after_turn'] = 9
    with pytest.raises(ValidationError, match='followup_after_unknown_turn'):
        validate(unknown_parent)
    duplicate = record(styles=('basics', 'implementation'), relations=('main', 'main'))
    duplicate['turns'][1]['turn'] = 0
    with pytest.raises(ValidationError, match='duplicate_turn_number'):
        validate(duplicate)
    with pytest.raises(ValidationError):
        validate(record(styles=('not-a-style',)))


def test_one_post_with_two_rounds_keeps_both_sessions():
    result = aggregate([record('s-1', round_name='first'), record('s-2', round_name='second')])
    assert result['stats']['ai-application|first|intern']['sessions'] == 1
    assert result['stats']['ai-application|second|intern']['sessions'] == 1
    assert len(result['dedup_notes']) == 2


def test_preview_and_complete_of_the_same_session_choose_the_complete_one():
    result = aggregate([record('s-1', completeness='partial', order='unknown'),
                        record('s-1', completeness='full')])
    assert result['stats']['ai-application|-|intern']['sessions'] == 1
    assert result['stats']['ai-application|-|intern']['complete_sessions'] == 1
    assert result['dedup_notes'][0]['reason'] == 'complete_over_preview'


def test_a_repost_is_deduplicated_and_an_ambiguous_marker_is_listed_apart():
    repost = aggregate([record('s-1'), record('s-1')])
    assert repost['stats']['ai-application|-|intern']['sessions'] == 1
    ambiguous = aggregate([record('s-1', completeness='partial', order='unknown'),
                           record('s-2', completeness='partial', order='unknown')])
    assert ambiguous['stats'] == {}
    assert sorted(ambiguous['ambiguous']) == ['s-1', 's-2']


def test_no_complete_session_means_null_frequency_and_a_disabled_profile():
    result = aggregate([record('s-1', completeness='partial', order='unknown')])
    group = result['stats']['ai-application|-|intern']
    assert group['style_rate'] is None and group['soft_weight'] is None
    assert result['profile']['enabled'] is False


def test_long_posts_do_not_dominate_the_turn_share():
    short = record('s-1', dedup='p-1', styles=('basics', 'implementation'),
                   relations=('main', 'followup'))
    long = record('s-2', dedup='p-2', styles=tuple(['basics'] * 20), relations=tuple(['main'] * 20))
    result = aggregate([short, long])
    share = result['stats']['ai-application|-|intern']['turn_share']['followup']
    # Median of per-session shares (0.5 and 0.0), not the pooled 1/22.
    assert share['median'] == 0.25
    assert share['range'] == [0.0, 0.5]


def test_sparse_groups_fall_back_to_insufficient():
    result = aggregate([record('s-1', dedup='p-1', styles=('basics',)),
                        record('s-2', dedup='p-2', styles=('basics',)),
                        record('s-3', dedup='p-3', styles=('basics',)),
                        record('s-4', dedup='p-4', styles=('implementation',))])
    weights = result['stats']['ai-application|-|intern']['soft_weight']
    assert weights['basics'] == 'common'
    assert weights['implementation'] == 'optional'


def test_input_order_is_idempotent_and_samples_drive_the_version():
    samples = [record('s-1', dedup='p-1'), record('s-2', dedup='p-2', styles=('implementation',))]
    forward = aggregate(samples)
    backward = aggregate(list(reversed(samples)))
    assert canonical(forward) == canonical(backward)
    added = aggregate(samples + [record('s-3', dedup='p-3')])
    assert added['profile']['version'] != forward['profile']['version']
    assert added['profile']['revision'] == forward['profile']['revision'] + 1
    withdrawn = aggregate(samples[:1])
    assert withdrawn['profile']['version'] != forward['profile']['version']

def test_the_pilot_asset_has_no_complete_session_so_nothing_is_estimated(project_root):
    rows = [json.loads(line) for line in (
        project_root / 'benchmarks/mianstack-question-annotation-v0.1/pilot.jsonl'
    ).read_text(encoding='utf-8').splitlines() if line.strip()]
    assert len(rows) == 6
    typed = [validate(row) for row in rows]
    assert all(record.session.completeness == 'partial' for record in typed)
    result = aggregate(rows)
    assert result['profile']['enabled'] is False
    assert all(group['style_rate'] is None for group in result['stats'].values())
def test_the_enabled_profile_is_reproducible_and_isolated_from_the_holdout(project_root):
    bench = project_root / 'benchmarks/mianstack-question-annotation-v0.1'
    dev = [json.loads(line) for line in (bench / 'dev.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
    holdout = [json.loads(line) for line in (bench / 'holdout.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
    result = aggregate(dev, focus=('ai-application', '', 'intern'))
    fixture = json.loads((project_root / 'fixtures/style-profile/ai-application-intern-first.json').read_text(encoding='utf-8'))
    assert result['profile']['enabled'] is True
    assert fixture['version'] == result['profile']['version']
    assert set(fixture['groups']) == {'ai-application||intern'}
    # The holdout group is a different round and is never part of the dev profile.
    assert {record.session.round for record in map(validate, holdout)} == {'second'}
    assert 'ai-application|second|intern' not in result['stats']


def test_the_counterfactual_pair_triggers_different_templates(project_root):
    from interview_agent.evaluation.mianstack_profile import TEMPLATES
    from interview_agent.interviews.style_profile import shadow_followup
    fixture = json.loads((project_root / 'fixtures/evaluation/style-counterfactual.json').read_text(encoding='utf-8'))
    question = fixture['first_question']
    for answer in fixture['answers']:
        value = {'style_profile_mode': 'on', 'answer': answer,
                 'style_profile': {'mode': 'on', 'group': 'ai-application||intern',
                                   'version': 'dev', 'hints': [], 'templates': list(TEMPLATES)},
                 'current_question': question}
        suggestion = shadow_followup(value, TEMPLATES)
        assert suggestion is not None, answer
        assert suggestion['template'] == answer['expected_template'], (answer, suggestion)
    # The two answers really differ (one clue) and both stay about the same question.
    texts = [answer['text'] for answer in fixture['answers']]
    assert texts[0] != texts[1] and all(text.startswith('我') for text in texts)