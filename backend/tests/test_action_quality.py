from hashlib import sha256
import json

import pytest

from interview_agent.evaluation.action_quality import (
    aggregate, agreement, build_review, load_rows, outcome, session_cases, template,
)


def submission(**values):
    return {'tool': 'submit_interview_action', 'status': 'ok', **values}


def case(execution, *, group='jd-a', split='development', arm='V2'):
    return {
        'group': group, 'split': split, 'execution': execution, 'evidence': {'arm': arm},
        'context': {'jd': '保障任务恢复与隔离', 'previous_question': '进度事件如何传给客户端？',
                    'answer': '进度事件没有序号。', 'remaining_seconds': 30},
    }


def score_pack(review):
    scores = template(review)
    for options in scores.values():
        for score in options.values():
            score['dimensions'] = dict.fromkeys(score['dimensions'], 2)
            score['reason'] = '符合岗位和当前动作条件'
    return scores


def test_same_question_scored_once_and_recovered_fallback_is_visible():
    question = {'topic_id': 'stream', 'text': '重连后如何补读进度？'}
    registered = outcome('ask_question', {**question, 'source': 'role_pack'}, [
        {'tool': 'submit_interview_action', 'status': 'error', 'error_code': 'answer_citation_required'},
        submission(adaptive_followup='fallback', adaptive_reason='quote_not_verbatim'),
    ], previous_topic='stream')
    adaptive = outcome('ask_question', {**question, 'source': 'answer_followup'}, [
        submission(adaptive_followup='accepted'),
    ], previous_topic='stream')
    cases = [case(registered), case(adaptive, arm='candidate')]
    review, key = build_review(cases, seed=4)
    assert (review, key) == build_review(cases, seed=4)
    assert len(review[0]['options']) == 1
    assert 'source' not in json.dumps(review) and 'candidate' not in json.dumps(review)
    first, second = aggregate(review, key, score_pack(review))
    assert first['eligible_quality'] == second['eligible_quality'] == 1.0
    assert first['rejections'] == ['answer_citation_required']
    assert first['fallbacks'] == ['quote_not_verbatim'] and not second['fallbacks']


def test_switch_and_finish_have_action_specific_scores():
    actions = [
        outcome('ask_question', {'topic_id': 'isolation', 'text': '租户隔离怎么做？'},
                [submission()], previous_topic='stream'),
        outcome('finish', None, [submission()], summary='剩余时间不足以开启新考点'),
    ]
    review, key = build_review([case(action) for action in actions])
    rows = {row['action']: row for row in aggregate(review, key, score_pack(review))}
    assert set(rows['switch']['dimensions']) == {'job_relevance', 'transition', 'no_fabrication'}
    assert set(rows['finish']['dimensions']) == {'timing', 'coverage', 'stop_reason'}
    assert rows['finish']['eligible_quality'] == 1


def test_unverified_or_unrated_decisions_never_enter_eligible_quality():
    question = {'topic_id': 'isolation', 'text': '租户隔离怎么做？'}
    review, key = build_review([
        case(outcome('ask_question', question, (), previous_topic='stream')),
        case(outcome('finish', None, [submission()])),
        case(outcome('ask_question', question, [submission()], previous_topic=None)),
    ])
    scores = score_pack(review)
    finish = next(label for label, option in review[0]['options'].items() if option['action'] == 'finish')
    scores['Q01'][finish] = {'dimensions': dict.fromkeys(scores['Q01'][finish]['dimensions']),
                             'reason': '没有记录停止依据', 'unknown': True}
    rows = {row['action']: row for row in aggregate(review, key, scores)}
    assert rows['switch']['quality'] == 1 and rows['switch']['eligible_quality'] is None
    assert rows['finish']['quality'] is None and rows['unknown']['quality'] is None
    with pytest.raises(ValueError, match='action_quality_score_invalid'):
        aggregate(review, key, template(review))


def test_jd_group_cannot_cross_splits():
    result = outcome('finish', None, [submission()])
    with pytest.raises(ValueError, match='action_quality_split_leak'):
        build_review([case(result), case(result, split='holdout')])


def test_load_checks_archive_hash(tmp_path):
    archive = tmp_path / 'output.json'
    data = b'[]'
    archive.write_bytes(data + b' ')
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'sources': [
        {'kind': 'decisions', 'asset': {'path': 'output.json', 'sha256': sha256(data).hexdigest()}},
    ]}), encoding='utf-8')
    with pytest.raises(ValueError, match='real_jd_archive_changed'):
        load_rows(manifest, tmp_path)


def test_agreement_counts_unique_options_and_preserves_unknown_and_disagreement():
    a = outcome('finish', None, [submission()], summary='达到题数上限')
    b = outcome('ask_question', {'topic_id': 'other', 'text': '租户隔离怎么做？'},
                [submission()], previous_topic='stream')
    review, key = build_review([case(a), case(a, arm='V3'), case(b)])
    first, second = score_pack(review), score_pack(review)
    for label, option in review[0]['options'].items():
        score = second['Q01'][label]
        if option['action'] == 'finish':
            score.update(unknown=True, reason='缺失 JD 覆盖')
            score['dimensions'] = dict.fromkeys(score['dimensions'])
        else:
            score['dimensions']['transition'] = 0
    report = agreement(review, key, first, second)
    dimensions = {(d['action'], d['dimension']): d for d in report['dimensions']}
    assert report['options'] == 2
    assert dimensions['finish', 'coverage']['exact_rate'] is None
    assert dimensions['finish', 'coverage']['unknown'] == 1
    assert dimensions['switch', 'job_relevance']['exact_rate'] == 1
    assert dimensions['switch', 'transition']['gap_two'] == 1
    assert len(report['differences']) == 1


def test_session_finish_requires_committed_action_and_completion():
    trial = {'events': [
        {'id': 'q', 'seq': 1, 'kind': 'question', 'payload': {'text': '如何恢复？', 'topic_id': 'stream'}},
        {'id': 'a', 'seq': 2, 'kind': 'answer', 'payload': {'text': '恢复事件。', 'question_id': 'q'}},
    ], 'report': {'stop_reason': 'question_limit', 'model_summary': '', 'jd_coverage': []},
        'completed': True, 'preparation': {'max_questions': 1}, 'run': {'tool_log': [submission()]}}
    spec = {'arm': 'baseline', 'turns': [1], 'group': 'jd-a', 'split': 'development',
            'asset': {'path': 'session.json'}, 'decisions': {'path': 'decisions.json'}}
    decisions = [{'questions_before': 1, 'status': 'SUCCEEDED', 'committed_action': 'finish',
                  'http_attempts': 1, 'operation_id': 'op'}]
    report = {'pairs': [{'arms': {'baseline': trial}}]}
    [row] = session_cases(report, decisions, '岗位正文', spec)
    assert row['execution']['action'] == 'finish' and row['execution']['protocol'] == 'accepted'
    assert row['context']['stop_reason'] == 'question_limit' and row['evidence']['event_id'] is None
    trial['completed'] = False
    with pytest.raises(ValueError, match='action_archive_session_mismatch'):
        list(session_cases(report, decisions, '岗位正文', spec))
