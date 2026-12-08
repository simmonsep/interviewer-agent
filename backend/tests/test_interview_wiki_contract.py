"""Wiki review responses keep the public-source evidence fields readable.

The stored evidence fragment may carry the Mianstack catalog coordinates kept by
migration 054.  Older rows predate them or store empty strings; a new row can
carry the real catalog entry and the page that was actually read.  Both shapes
must serialize through the review response without dropping unknown-field
rejection.
"""
import pytest
from pydantic import ValidationError

from interview_agent.interview_wiki.repository import view
from interview_agent.interview_wiki.routes import WikiListView

IDENTITY = '00000000-0000-0000-0000-000000000001'
BASE = {
    'id': 'experience-public-1', 'title': '合成公开面经',
    'url': 'https://www.nowcoder.com/discuss/310001',
    'quote': '面试官问：怎样从等待事件找出最长阻塞链的根事务？',
    'content_sha256': 'a' * 64, 'fetched_at': '2026-11-27T00:00:00+00:00',
    'target_quote': '负责 PostgreSQL 的锁等待诊断',
}


def listed(reference):
    row = {
        'id': IDENTITY, 'topic_key': 'requirement-lock-wait', 'version': 1,
        'status': 'pending', 'source_event_id': None, 'source_kind': 'public_source',
        'source_public_id': IDENTITY,
        'document': {
            'title': '锁等待诊断', 'question': '怎样找到最先持锁的事务？',
            'probe': '', 'kind': 'scenario', 'difficulty': 'intermediate',
            'experience_reference': reference,
        },
    }
    return WikiListView.model_validate({'items': [view(row)]}).items[0].document.experience_reference


def test_legacy_reference_without_catalog_fields_stays_readable():
    reference = listed(BASE)
    assert reference.catalog_id == ''
    assert reference.catalog_url == ''
    assert reference.read_url == ''
    assert 'target_quote' not in reference.model_dump()


def test_empty_catalog_fields_stay_readable():
    reference = listed({**BASE, 'catalog_id': '', 'catalog_url': '', 'read_url': ''})
    assert (reference.catalog_id, reference.catalog_url, reference.read_url) == ('', '', '')


def test_new_mianstack_reference_returns_catalog_and_read_url():
    reference = listed({
        **BASE,
        'catalog_id': 'mj-nc-2026-2550',
        'catalog_url': 'https://mianstack.com/interview/mj-nc-2026-2550',
        'read_url': 'https://mianstack.com/interview/mj-nc-2026-2550/?view=questions',
    })
    assert reference.catalog_id == 'mj-nc-2026-2550'
    assert reference.catalog_url == 'https://mianstack.com/interview/mj-nc-2026-2550'
    assert reference.read_url == 'https://mianstack.com/interview/mj-nc-2026-2550/?view=questions'


def test_unknown_reference_field_is_still_rejected():
    with pytest.raises(ValidationError, match='extra_forbidden'):
        listed({**BASE, 'unexpected_provenance': 'x'})
