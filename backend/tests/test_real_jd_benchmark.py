from copy import deepcopy
from hashlib import sha256

import pytest

from interview_agent.evaluation.real_jd import archived_file, attempt, review_scores, with_replacement


def test_archive_paths_pin_content_and_remain_private(tmp_path):
    root = tmp_path / '.private'
    root.mkdir()
    archive = root / 'report.json'
    archive.write_bytes(b'{}')
    asset = {'path': 'report.json', 'sha256': sha256(b'{}').hexdigest()}
    assert archived_file(root, asset) == archive
    archive.write_bytes(b'[]')
    with pytest.raises(ValueError, match='real_jd_archive_changed'):
        archived_file(root, asset)
    with pytest.raises(ValueError, match='real_jd_private_path_required'):
        archived_file(root, {**asset, 'path': '../public.json'})


def test_published_wiki_and_duplicate_query_are_independent_measures():
    wiki = {'id': 'published', 'version': 2, 'topic_key': 'retrieval'}
    arm = {
        'events': [{'id': 'opening', 'kind': 'question', 'payload': {'source': 'wiki_reused', 'wiki': wiki}}],
        'report': {'experience_references': [{'origin': 'wiki_reused', 'wiki': wiki,
                                               'question_event_ids': ['opening']}]},
        'experience_attribution': {'delivered_passages': 2},
        'search_http': [{'kind': 'search', 'query': 'Python'}, {'kind': 'post'}],
        'search_audit': {'original_query_requests': 0, 'total_requests': 1, 'post_requests': 1},
    }
    evidence = attempt('retrieval', 'C', arm, 1, original_query='RAG')
    assert evidence['asked_by_source'] == {'wiki_reused': 1}
    assert evidence['cited_questions_by_origin'] == {'wiki_reused': 1}
    assert evidence['experience_passages_delivered'] == 2
    assert evidence['official_scope_deliveries'] is None
    assert evidence['original_query_requests'] == 0 and evidence['search_requests'] == 1

    broken = deepcopy(arm)
    broken['report']['experience_references'][0]['question_event_ids'] = ['foreign']
    with pytest.raises(ValueError, match='real_jd_citation_not_linked_to_question'):
        attempt('retrieval', 'C', broken, 1, original_query='RAG')

    broken = deepcopy(arm)
    broken['search_http'][0]['query'] = 'RAG'
    with pytest.raises(ValueError, match='real_jd_query_trace_mismatch'):
        attempt('retrieval', 'C', broken, 1, original_query='RAG')


def test_review_uses_unblinded_mapping_and_keeps_not_applicable_scores():
    scores = {'relevance': 2, 'depth': 1, 'premise': 2, 'continuity': None}
    rows = [{'case': 'role', 'label': 'Y', 'question': 1, 'scores': scores}]
    attempts = [{'case': 'role', 'arm': 'B', 'questions': 2}, {'case': 'role', 'arm': 'C', 'questions': 2}]
    assert review_scores(rows, {'role': {'X': 'C', 'Y': 'B'}}, attempts) == [{**rows[0], 'arm': 'B'}]
    with pytest.raises(ValueError, match='real_jd_review_mapping_invalid'):
        review_scores(rows * 2, {'role': {'X': 'C', 'Y': 'B'}}, attempts)


def test_replacement_receipt_does_not_inherit_original_scores(tmp_path):
    refreshed = tmp_path / 'new'
    refreshed.mkdir()
    (refreshed / 'report.json').write_bytes(b'{}')
    old = {'id': 'F07Z-226', 'review': ['old-score'],
           'files': {'report': {'path': 'original/report.json'}, 'blind_review': {'path': 'old.md'}}}
    manifest = {'runs': [old]}
    replacement = with_replacement(tmp_path, manifest, f'F07Z-226={refreshed}')['runs'][0]
    assert 'review' not in replacement and 'blind_review' not in replacement['files']
    assert replacement['files']['report']['path'] == 'new/report.json'
    assert manifest['runs'][0]['review'] == ['old-score']
