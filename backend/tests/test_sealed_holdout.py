"""Item 5: the sealed holdout is intact and is not used as tuning material."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REAL = ROOT / 'fixtures/evaluation/real-jobs'
SEALED = json.loads((REAL / 'sealed/manifest.json').read_text(encoding='utf-8'))
DAILY = json.loads((REAL / 'manifest.json').read_text(encoding='utf-8'))


def test_the_sealed_holdout_fingerprint_matches():
    text = (REAL / 'sealed' / SEALED['text_file']).read_bytes()
    assert hashlib.sha256(text).hexdigest() == SEALED['text_sha256']
    assert SEALED['sealed'] is True


def test_the_sealed_holdout_is_deduplicated_from_the_daily_jobs():
    daily_hashes = {job['text_sha256'] for job in DAILY['jobs']}
    daily_companies = {job['company'] for job in DAILY['jobs']}
    assert SEALED['text_sha256'] not in daily_hashes
    assert SEALED['company'] not in daily_companies
    # No tuning material may reference it: the sealed text is only in the sealed dir.
    for path in (ROOT / 'fixtures/evaluation').rglob('*'):
        if path.is_file() and path.parent != REAL / 'sealed' and path.suffix in ('.json', '.md'):
            assert '沐晨' not in path.read_text(encoding='utf-8', errors='ignore'), path
