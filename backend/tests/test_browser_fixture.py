"""Offline checks for the synthetic browser fixture entry.

The real preparation touches PG through the product sign-up API and the existing
public-source save path; these tests inject a client and seed function so the
account naming, environment file and replay contract stay reviewable without a
database.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from interview_agent.connectors.interview_experiences import post_url
from interview_agent.evaluation import browser_fixture as fixture
from interview_agent.question_banks.public_sources import topic_key


class _Response:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


class _Client:
    def __init__(self):
        self.posts = []
        self.headers = {}

    def post(self, path, json=None):
        self.posts.append((path, json))
        email = json['email']
        return _Response(200, {'user': {'id': 'user-' + email.split('@')[0]}})


def _api(**updates):
    value = {
        'mode': 'test',
        'database': SimpleNamespace(dbname='py_interview_test', host='127.0.0.1',
                                    port=5432),
        'origin': fixture.API_ORIGIN,
        'assessment_mode': 'scripted',
    }
    value.update(updates)
    return SimpleNamespace(**value)


def test_fixture_source_is_synthetic_and_wiki_compatible():
    source = fixture.fixture_source()
    assert source['title'] == fixture.SOURCE_TITLE
    assert source['url'] == fixture.SOURCE_URL
    assert post_url(source['url']) == source['url']
    assert 16 <= len(source['excerpt']) <= 240
    assert len(source['content_sha256']) == 64
    assert topic_key(source['target_quote'])


def test_fixture_replay_returns_the_checked_in_list_and_details():
    listing = fixture.fixture_replay(httpx.Request('POST', 'https://example.invalid/list'))
    assert listing.status_code == 200
    assert [item['id'] for item in listing.json()['data']['items']] == ['81001', '81002']

    detail = fixture.fixture_replay(
        httpx.Request('GET', 'https://example.invalid/detail?id=81001'))
    assert detail.status_code == 200
    assert detail.json()['data']['name'] == '合成Java接口开发实习'

    missing = fixture.fixture_replay(
        httpx.Request('GET', 'https://example.invalid/detail?id=99999'))
    assert missing.status_code == 404


def test_prepare_creates_distinct_accounts_and_a_sourceable_env(tmp_path):
    client = _Client()
    seen = []

    def seed(user_id, source):
        seen.append((user_id, source))
        return 'source-row-1'

    prepared = fixture.prepare(_api(), run_id='a' * 12, out_dir=tmp_path,
                                client=client, seed=seed)

    assert [path for path, _ in client.posts] == ['/api/auth/sign-up/email'] * 2
    assert prepared['accounts']['full_flow']['email'] != \
        prepared['accounts']['public_sources']['email']
    assert seen and seen[0][1]['title'] == fixture.SOURCE_TITLE
    assert prepared['public_source']['id'] == 'source-row-1'

    exported = json.loads((tmp_path / 'fixture.json').read_text(encoding='utf-8'))
    assert exported['schema'] == fixture.SCHEMA
    assert Path(exported['outputs']['full_flow']).is_dir()
    assert Path(exported['outputs']['oc18']).is_dir()

    env = exported['environment']
    selected = json.loads(env['SELECTED_JOB_FIXTURE'])
    assert selected['email'] == prepared['accounts']['full_flow']['email']
    assert Path(selected['out']).is_dir()
    assert env['PUBLIC_SOURCES_BASE'] == 'http://127.0.0.1:5174'
    assert env['OC18_BASE'] == 'http://127.0.0.1:5174'
    assert 'export SELECTED_JOB_FIXTURE=' in (tmp_path / 'fixture.env').read_text(
        encoding='utf-8')


def test_fixture_settings_require_the_isolated_loopback_pair():
    fixture.validate_fixture_settings(_api())
    with pytest.raises(ValueError, match='browser_fixture_requires_test_database'):
        fixture.validate_fixture_settings(_api(mode='development'))
    with pytest.raises(ValueError, match='browser_fixture_requires_loopback_api_origin'):
        fixture.validate_fixture_settings(_api(origin='http://127.0.0.1:9999'))
    with pytest.raises(ValueError, match='browser_fixture_requires_scripted_assessment'):
        fixture.validate_fixture_settings(_api(assessment_mode='live'))

    worker = SimpleNamespace(
        mode='test', database=SimpleNamespace(dbname='py_interview_test',
                                              host='127.0.0.1', port=5432),
        redis=SimpleNamespace(db=1), assessment_mode='scripted')
    fixture.validate_fixture_settings(_api(), worker)
    with pytest.raises(ValueError, match='browser_fixture_requires_test_redis_db_1'):
        fixture.validate_fixture_settings(
            _api(), SimpleNamespace(**{**worker.__dict__,
                                       'redis': SimpleNamespace(db=0)}))
