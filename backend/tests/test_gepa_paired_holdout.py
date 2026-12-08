from hashlib import sha256
import json

import pytest

pytest.importorskip('gepa')

from interview_agent.evaluation.followup_prompt import scope_for  # noqa: E402
from interview_agent.evaluation.gepa_paired_holdout import answer_variant_diagnostics, blind_questions, load_holdout  # noqa: E402
from interview_agent.evaluation.gepa_paired_live import instruction_digests  # noqa: E402
from interview_agent.evaluation.reviews import item_hash  # noqa: E402


def case():
    return {'id': 'new', 'family': 'new-job', 'job_id': '123', 'jd': 'Agent SSE 恢复',
            'question': '断线后怎么恢复？', 'answer': '目前没有事件序号。', 'probe': '有哪些状态？'}


def test_holdout_rejects_changed_source_or_previously_used_job(tmp_path):
    raw_path = tmp_path / 'source.json'
    raw = b'{"id":123,"content":"job description"}'
    raw_path.write_bytes(raw)
    row = {**case(), 'archive': {'path': 'source.json', 'sha256': sha256(raw).hexdigest()}}
    path = tmp_path / 'plan.json'
    plan = {'cases': [row], 'excluded_families': [], 'excluded_job_ids': [],
            'instruction_sha256': instruction_digests(), 'scope_sha256': {'new': item_hash(scope_for(row))}}
    path.write_text(json.dumps(plan), encoding='utf-8')
    assert load_holdout(path)['cases'] == [row]
    plan['excluded_job_ids'] = ['123']
    path.write_text(json.dumps(plan), encoding='utf-8')
    with pytest.raises(ValueError, match='holdout_source_invalid'):
        load_holdout(path)
    raw_path.write_bytes(raw + b' ')
    with pytest.raises(ValueError, match='real_jd_archive_changed'):
        load_holdout(path)


def test_blind_pack_shows_published_questions_without_scores_or_versions():
    row = {'case': 'new', 'status': 'win',
           'baseline': {'question': {'text': '有哪些状态？', 'source': 'role_pack'}},
           'candidate': {'question': {'text': '补读缺失事件要依赖哪个信号？', 'source': 'answer_followup'}}}
    [review], key = blind_questions([case()], [row])
    assert set(review) == {'id', 'jd', 'previous_question', 'answer', 'options'}
    assert set(review['options'].values()) == {'有哪些状态？', '补读缺失事件要依赖哪个信号？'}
    assert review['options'][next(k for k, v in key['H01'].items() if v == 'candidate')] == row['candidate']['question']['text']


def test_holdout_allows_distinct_answers_under_one_frozen_job_group(tmp_path):
    source = b'{"id":123,"content":"job description"}'
    (tmp_path / 'source.json').write_bytes(source)
    first = {**case(), 'archive': {'path': 'source.json', 'sha256': sha256(source).hexdigest()}}
    second = {**first, 'id': 'new-2', 'answer': '旧缓存没有刷新。'}
    path = tmp_path / 'plan.json'

    def write_plan(*cases, exclusions=()):
        plan = {'cases': cases, 'excluded_families': exclusions, 'excluded_job_ids': [],
                'instruction_sha256': instruction_digests(),
                'scope_sha256': {row['id']: item_hash(scope_for(row)) for row in cases}}
        path.write_text(json.dumps(plan), encoding='utf-8')

    write_plan(first, second)
    assert load_holdout(path)['cases'] == [first, second]
    for bad in ({**second, 'family': 'alias'}, {**second, 'jd': 'different projection'}, {**first, 'id': 'new-2'}):
        write_plan(first, bad)
        with pytest.raises(ValueError, match='holdout_case_overlap'):
            load_holdout(path)
    write_plan(first, second, exclusions=['new-job'])
    with pytest.raises(ValueError, match='holdout_case_overlap'):
        load_holdout(path)


def test_variant_diagnostic_ignores_the_quoted_prefix_and_reports_missing_output():
    first = case()
    second = {**first, 'id': 'new-2', 'answer': '旧缓存没有刷新。'}
    followup = '如何复现这个问题？'
    rows = [{'case': row['id'], 'baseline': {'question': None}, 'candidate': {'question': {
        'text': f"你提到「{row['answer']}」。{followup}",
        'adaptive_followup': {'question': followup},
    }}} for row in (first, second)]
    [report] = answer_variant_diagnostics([first, second], rows)
    assert report['arms']['candidate'] == {'published': 2, 'distinct_bodies': 1,
                                          'repeated_across_answers': [['new', 'new-2']]}
    assert report['arms']['baseline']['published'] == 0
    assert answer_variant_diagnostics([first, {**second, 'family': 'elsewhere'}], rows) == []
