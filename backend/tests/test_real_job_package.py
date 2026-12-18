"""The archived real-job package: verbatim text, fingerprints, usable by the offline chain."""
import hashlib
import json
from pathlib import Path

from interview_agent.business_profile import build, digest
from interview_agent.interviews.catalog import pack
from interview_agent.interviews.jd_coverage import requirements

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / 'fixtures/evaluation/real-jobs'
MANIFEST = json.loads((DIRECTORY / 'manifest.json').read_text(encoding='utf-8'))


def jd_text(job):
    return (DIRECTORY / job['text_file']).read_text(encoding='utf-8')


def test_every_jd_is_fingerprinted_and_the_file_matches():
    for job in MANIFEST['jobs']:
        raw = (DIRECTORY / job['text_file']).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == job['text_sha256'], job['id']
        assert raw.decode('utf-8') == jd_text(job)


def test_sources_are_public_and_simulated_conditions_are_labelled():
    for job in MANIFEST['jobs']:
        assert job['source_url'].startswith('https://')
        assert job['company_public_facts'], job['id']
        assert job['simulated_conditions']
        assert all('模拟' in item['label'] for item in job['simulated_conditions']), job['id']


def test_one_dev_job_and_one_holdout():
    assert sorted(job['split'] for job in MANIFEST['jobs']) == ['dev', 'holdout']


def test_each_real_jd_yields_requirements_with_candidates():
    topics = pack('java-backend')['topics']
    results = {}
    for job in MANIFEST['jobs']:
        rows = requirements(jd_text(job), topics)
        assert rows, job['id']
        results[job['id']] = {
            'clauses': len(rows),
            'core': sum(1 for row in rows if row['importance'] == 'core'),
            'with_candidates': sum(1 for row in rows if row['candidates']),
        }
        assert results[job['id']]['core'] >= 1, job['id']
    print(json.dumps(results, ensure_ascii=False))


def test_profile_is_deterministic_on_real_text_and_never_calls_simulation_a_fact():
    for job in MANIFEST['jobs']:
        target = {'kind': 'user_jd', 'title': job['title'], 'requirements': jd_text(job),
                  'source_url': job['source_url'], 'content_sha256': job['text_sha256']}
        first = build(target, [])
        assert digest(first) == digest(build(target, []))
        assert all(item['label'].startswith('模拟') for item in first['simulated'])
