import pytest

from interview_agent.evaluation.followup_quality import (
    RUBRIC_KEYS, aggregate, blind_pack, citation_gates, hard_gates, score_template,
    suite_rows, validate_scores,
)


def row(**overrides):
    base = {
        'id': 'G01', 'jd': 'JD 文本', 'previous_question': '你会用什么事件区分任务进行中和最终结果已经可读？',
        'answer': '我会先创建任务，但目前没有为每条进度事件保存序号。', 'answer_id': 'answer-1',
        'registered': '如果断线后进度事件没有序号，恢复时如何保证不漏读、不乱序、不重复？',
        'adaptive': '断线恢复后如何保证进度事件不漏读、不乱序、不重复？',
        'adaptive_quote': '目前没有为每条进度事件保存序号',
    }
    base.update(overrides)
    return base


def test_blind_pack_hides_option_kind_and_keeps_key_separate():
    review, key = blind_pack([row()], seed=3)
    assert len(review) == 1 and review[0]['id'] == 'Q01'
    assert set(review[0]) == {'id', 'jd', 'previous_question', 'answer', 'X', 'Y'}
    assert {key['Q01']['X']['kind'], key['Q01']['Y']['kind']} == {'registered', 'adaptive'}
    for label in ('X', 'Y'):
        assert review[0][label] in (row()['registered'], f"你刚才提到「{row()['adaptive_quote']}」。{row()['adaptive']}")
        assert key['Q01'][label]['hard'] == []
    adaptive = next(label for label in ('X', 'Y') if key['Q01'][label]['kind'] == 'adaptive')
    assert review[0][adaptive].startswith('你刚才提到「目前没有为每条进度事件保存序号」。')


def test_blind_pack_is_deterministic_for_the_same_seed():
    first, _ = blind_pack([row()], seed=7)
    second, _ = blind_pack([row()], seed=7)
    assert first == second


def test_hard_gates_detect_empty_non_question_duplicate_and_length():
    assert hard_gates('') == ['empty']
    assert 'not_a_question' in hard_gates('旧记录会先失效')
    assert 'duplicate_previous' in hard_gates(row()['previous_question'],
                                              previous_question=row()['previous_question'])
    assert 'duplicate_forbidden' in hard_gates(row()['registered'], forbidden=[row()['registered']])
    assert 'too_long' in hard_gates('会吗？' + '补' * 400)
    assert 'too_long' in hard_gates('会吗？' + '补' * 180, max_length=180)
    assert hard_gates('缓存键加入数据版本后，旧记录应在哪一步失效？') == []


def test_citation_gates_mirror_the_product_rule():
    answer = row()['answer']
    assert citation_gates(answer, 'answer-1', expected_answer_id='answer-1',
                          quote='目前没有为每条进度事件保存序号') == []
    assert citation_gates(answer, 'other', expected_answer_id='answer-1',
                          quote='目前没有为每条进度事件保存序号') == ['answer_id_mismatch']
    assert citation_gates(answer, 'answer-1', expected_answer_id='answer-1',
                          quote='我的生产环境发生了严重故障') == ['quote_not_verbatim']
    assert citation_gates(answer, 'answer-1', expected_answer_id='answer-1', quote='序号') == ['quote_too_short']


def _complete_scores(review, key=None, *, registered=0, adaptive=2):
    scores = {}
    for row in review:
        scores[row['id']] = {}
        for label in ('X', 'Y'):
            if key:
                value = registered if key[row['id']][label]['kind'] == 'registered' else adaptive
            else:
                value = registered if label == 'X' else adaptive
            scores[row['id']][label] = {name: value for name in RUBRIC_KEYS}
    return scores


def test_aggregate_requires_every_row_and_dimension():
    review, _ = blind_pack([row()], seed=1)
    template = score_template(review)
    with pytest.raises(ValueError, match='scores_value_invalid'):
        validate_scores(template, review)
    partial = _complete_scores(review)
    partial['Q01']['X'].pop(RUBRIC_KEYS[0])
    with pytest.raises(ValueError, match='scores_dimensions_mismatch'):
        validate_scores(partial, review)
    bad = _complete_scores(review)
    bad['Q01']['X'][RUBRIC_KEYS[0]] = 3
    with pytest.raises(ValueError, match='scores_value_invalid'):
        validate_scores(bad, review)
    assert validate_scores(_complete_scores(review), review)


def test_aggregate_joins_key_only_after_scores_are_complete():
    review, key = blind_pack([row()], seed=1)
    scores = _complete_scores(review, key, registered=0, adaptive=2)
    summary = aggregate(scores, review, key)
    assert summary['rows'] == 1
    assert summary['groups']['registered']['overall'] == 0.0
    assert summary['groups']['adaptive']['overall'] == 2.0
    assert summary['groups']['registered']['hard'] == {}

    incomplete = {'Q01': {'X': {name: 0 for name in RUBRIC_KEYS}}}
    with pytest.raises(ValueError, match='scores_labels_mismatch'):
        aggregate(incomplete, review, key)


def test_aggregate_without_key_stays_blind():
    review, _ = blind_pack([row()], seed=1)
    summary = aggregate(_complete_scores(review), review)
    assert set(summary['groups']) == {'X', 'Y'}


def test_suite_rows_use_frozen_probe_and_question_payload_rendering(monkeypatch, tmp_path):
    case = {'id': 'G01', 'jd': 'JD', 'question': '原问？', 'probe': '登记 probe？',
            'answer': '回答。'}
    monkeypatch.setattr('interview_agent.evaluation.followup_prompt.load',
                        lambda _directory: ({}, [case], {}))
    rows = suite_rows(tmp_path, {'G01': {'quote': '缓存键也只包含查询文本', 'question': '旧记录会在哪一步失效？'}})
    assert rows[0]['registered'] == '登记 probe？'
    review, key = blind_pack(rows)
    adaptive = next(label for label in ('X', 'Y') if key['Q01'][label]['kind'] == 'adaptive')
    assert review[0][adaptive] == '你刚才提到「缓存键也只包含查询文本」。旧记录会在哪一步失效？'
    with pytest.raises(ValueError, match='candidate_missing'):
        suite_rows(tmp_path, {})
