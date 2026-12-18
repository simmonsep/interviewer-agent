"""E2-A1 data integrity: the versioned recall corpus v0.2 and its manifest."""
import json
from hashlib import sha256
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / 'benchmarks' / 'interview-recall-v0.2'


def read_jsonl(name):
    return [json.loads(line) for line in (BENCH / name).read_text(encoding='utf-8').splitlines()
            if line.strip()]


@pytest.fixture(scope='module')
def manifest():
    return json.loads((BENCH / 'manifest.json').read_text(encoding='utf-8'))


def test_the_manifest_hashes_match_the_files(manifest):
    for name, expected in manifest['sha256'].items():
        assert sha256((BENCH / name).read_bytes()).hexdigest() == expected, name


def test_the_corpus_has_the_planned_size_and_distractor_share(manifest):
    corpus = read_jsonl('corpus.jsonl')
    assert 100 <= len(corpus) <= 120
    assert 0.25 <= manifest['distractor_ratio'] <= 0.30
    assert len({item['id'] for item in corpus}) == len(corpus)
    assert len({item['content_sha256'] for item in corpus}) == len(corpus)
    for item in corpus:
        assert item['content_sha256'] == sha256(item['text'].encode()).hexdigest()
    assert {item['domain'] for item in corpus} >= {'ai-agent-rag', 'java-backend', 'distributed-data',
                                                  'distractor'}


def test_the_queries_cover_the_planned_groups():
    queries = read_jsonl('queries.jsonl')
    jds = {job['id']: job for job in json.loads((BENCH / 'jds.json').read_text(encoding='utf-8'))}
    positive = [row for row in queries if row['kind'] == 'capability']
    negative = [row for row in queries if row.get('expect_zero_relevant')]
    assert len(positive) >= 24
    assert len(negative) == 12
    ood = {job_id for job_id, job in jds.items() if job_id.startswith('jd-ood')}
    assert len(ood) == 2
    assert {row['jd_id'] for row in negative} == ood
    assert all(row['jd_id'] in jds for row in queries)
    assert {row['split'] for row in queries} <= {'dev', 'val', 'holdout'}


def test_the_jd_splits_are_deduplicated_and_held_out():
    jobs = json.loads((BENCH / 'jds.json').read_text(encoding='utf-8'))
    positive = [job for job in jobs if not job['id'].startswith('jd-ood')]
    assert sorted(job['split'] for job in positive) == ['dev', 'dev', 'holdout', 'val']
    assert len({job['company'] for job in jobs}) == len(jobs)
    assert len({sha256(job['text'].encode()).hexdigest() for job in jobs}) == len(jobs)
    holdout = next(job for job in positive if job['split'] == 'holdout')
    # The holdout hash is frozen in the manifest: changing its text breaks this.
    queries = read_jsonl('queries.jsonl')
    assert any(row['jd_id'] == holdout['id'] for row in queries)


def test_v01_is_untouched():
    old = ROOT / 'benchmarks' / 'interview-recall-v0.1'
    assert (old / 'manifest.json').is_file()
    assert json.loads((old / 'manifest.json').read_text(encoding='utf-8'))['version'] == 'interview-recall-v0.1'
