import json
import os
from pathlib import Path

import pytest

from interview_agent.evaluation.__main__ import write
from interview_agent.evaluation.question_bank_hybrid import (
    EXACT_TITLE_TERMS, alias_keywords, embedding_input, fingerprint, main, measure, rrf,
)
from interview_agent.evaluation.real_jd import private_path
from interview_agent.evaluation.suite import sha
from interview_agent.interviews import jd_coverage
from test_interview_prep_repository import checkpoints, context
from test_jd_funnel_capture import capture_case
from test_postgres import pg_settings
from test_worker import worker_settings


def diagnostic(project_root, identity):
    payload = json.loads((project_root / 'benchmarks/question-bank-hybrid-v0.1/cases.json').read_bytes())
    return next(case for case in payload['cases'] if case['id'] == identity)


def test_rank_fusion_does_not_double_count_duplicates():
    assert rrf(['one', 'one', 'two'], ['two', 'three']) == ['two', 'one', 'three']


def test_embedding_input_only_contains_eligible_titles_and_questions(project_root):
    case = diagnostic(project_root, 'eligibility')
    case['bank'][0]['reference'] = 'private-answer-key'
    prepared = embedding_input([case])
    assert set(prepared['eligibility']['passages']) == {'form', 'db'}
    assert 'private-answer-key' not in str(prepared)
    scores = {'input_sha256': fingerprint(prepared), 'scores': {'eligibility': {'form': .9, 'db': .8, 'other': .99}}}
    with pytest.raises(ValueError, match='hybrid_embedding_scope_mismatch'):
        measure([case], scores)
    scores['input_sha256'] = 'old'
    with pytest.raises(ValueError, match='hybrid_embedding_input_mismatch'):
        measure([case], scores)


def test_reports_no_match_case_separately_from_recall(project_root):
    case = diagnostic(project_root, 'wrong-domain')
    prepared = embedding_input([case])
    scores = {'input_sha256': fingerprint(prepared), 'scores': {'wrong-domain': dict.fromkeys(
        prepared['wrong-domain']['passages'], .85)}}
    result = measure([case], scores)['cases'][0]['runs']
    assert result['lexical']['false_positive_no_match'] is False
    assert result['hybrid']['recall_at_5'] is None and result['hybrid']['false_positive_no_match'] is True
    assert result['qualified_hybrid']['false_positive_no_match'] is False


def test_holdout_cli_uses_archived_jd_without_diagnostic_cases(project_root, tmp_path):
    source = tmp_path / 'employer.json'
    job = {'id': 1, 'absolute_url': 'https://example.com/jobs/1', 'content': 'Audio'}
    source.write_text(json.dumps(job), encoding='utf-8')
    case = diagnostic(project_root, 'wrong-domain')
    case.update(archive={'path': source.name, 'sha256': sha(source)}, job_id='1',
                source_url=job['absolute_url'])
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'cases': [case]}, ensure_ascii=False), encoding='utf-8')
    output = tmp_path / 'report.json'
    args = ['report', '--real-jd', str(manifest), '--out', str(output)]
    main(args)
    report = json.loads(output.read_bytes())
    assert [row['id'] for row in report['cases']] == [case['id']]
    assert report['suite_sha256'] == fingerprint([case])
    source.write_text(json.dumps(job | {'content': 'changed'}), encoding='utf-8')
    with pytest.raises(ValueError, match='real_jd_archive_changed'):
        main(args)


@pytest.mark.postgres
@pytest.mark.redis
@pytest.mark.skipif(not os.environ.get('PY_INTERVIEW_HYBRID_CAPTURE'), reason='local comparison opt-in')
def test_alias_replay_captures_actual_scripted_questions(context, worker_settings, pg_settings,
                                                        project_root, tmp_path, monkeypatch):
    private = project_root / '.private'
    manifest = private_path(private, Path(os.environ['PY_INTERVIEW_JD_FUNNEL_MANIFEST']).resolve())
    out = private_path(private, Path(os.environ['PY_INTERVIEW_HYBRID_CAPTURE']).resolve())
    assert not out.exists()
    real_cases = json.loads(manifest.read_bytes())['cases']
    client, _, _uid = context
    baseline = jd_coverage.requirements

    def with_aliases(jd, topics):
        return baseline(jd, topics, keyword_fn=alias_keywords, exact_title_terms=EXACT_TITLE_TERMS)

    rows = []
    for case in real_cases:
        before = capture_case(client, worker_settings, pg_settings[1], tmp_path, case, mode='general')
        with monkeypatch.context() as patch:
            patch.setattr(jd_coverage, 'requirements', with_aliases)
            after = capture_case(client, worker_settings, pg_settings[1], tmp_path, case, mode='alias')
        relevant = {identity for identity, label in case['labels'].items() if label['kind'] == 'relevant'}
        if relevant:
            assert relevant <= set(before['stages']['retrieved'])
        else:
            for captured in (before, after):
                assert captured['stages']['displayed'] == captured['stages']['asked'] == []
                assert any(event['payload']['source'] == 'jd_generated'
                           for event in captured['session']['events'] if event['kind'] == 'question')
        rows.append({'case': case['id'], 'baseline': before['stages'], 'alias': after['stages'],
                     'baseline_questions': [e['payload']['text'] for e in before['session']['events'] if e['kind'] == 'question'],
                     'alias_questions': [e['payload']['text'] for e in after['session']['events'] if e['kind'] == 'question']})
    write(out, {'runs': rows})
