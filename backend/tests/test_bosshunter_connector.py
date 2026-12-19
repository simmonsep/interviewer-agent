"""BossHunter loopback-only read connector: SSRF guards, bounds and defensive mapping."""
import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest

from interview_agent.connectors import bosshunter
from interview_agent.connectors import bosshunter_settings as settings
from interview_agent.connectors.routes import CONNECTOR_INFO
from interview_agent.storage.errors import ApiError

from test_postgres import pg_settings  # noqa: F401  (pytest fixture reuse)


def run(coro):
    return asyncio.run(coro)


def client_for(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=2)


def code_of(error):
    return getattr(error.value, 'code', None)


def test_endpoint_only_accepts_a_plain_loopback_http_origin():
    assert settings.validate_base_url('http://127.0.0.1:8686') == 'http://127.0.0.1:8686'
    assert settings.validate_base_url('http://localhost:8686/') == 'http://localhost:8686'
    for bad in ('http://203.0.113.10:8686', 'http://169.254.169.254', 'http://0.0.0.0:8686',
                'http://example.com:8686', 'https://127.0.0.1:8686', 'file:///etc/passwd',
                'http://user:pass@127.0.0.1:8686', 'http://127.0.0.1:8686/?q=1',
                'http://127.0.0.1:8686/#x', 'http://127.0.0.1', 'http://127.0.0.1:0',
                'http://127.0.0.1:70000', 'http://[::1]:8686'):
        with pytest.raises(ApiError) as caught:
            settings.validate_base_url(bad)
        assert code_of(caught) == 'bosshunter_endpoint_not_loopback', bad


def test_settings_store_only_the_loopback_address(tmp_path):
    path = tmp_path / 'bosshunter.json'
    assert settings.load(path) == settings.DEFAULT_BASE_URL
    assert settings.save(path, settings.BossHunterSettingsInput(
        base_url='http://localhost:9999')) == 'http://localhost:9999'
    stored = json.loads(path.read_text(encoding='utf-8'))
    assert stored == {'base_url': 'http://localhost:9999'}
    assert 'key' not in json.dumps(stored).lower() and 'cookie' not in json.dumps(stored).lower()
    path.write_text('{"base_url":"http://evil.example.com"}', encoding='utf-8')
    assert settings.load(path) == settings.DEFAULT_BASE_URL


def test_health_accepts_the_documented_probe_and_a_healthy_alias():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        assert request.method == 'GET'
        if request.url.path == '/health':
            return httpx.Response(404, json={'detail': 'not found'})
        return httpx.Response(200, json={'ok': True, 'version': '0.3.1'})

    async def scenario():
        async with client_for(handler) as client:
            return await bosshunter.check_health('http://127.0.0.1:8686', client)

    health = run(scenario())
    assert health.status == 'ok' and health.version == '0.3.1'
    assert seen == [('GET', '/health'), ('GET', '/api/health')]


def test_jobs_are_defensively_mapped_and_deduplicated():
    payload = {'data': {'total': 3, 'items': [
        {'id': 'j-1', 'job_title': '数据平台实习', 'company_name': '合成公司',
         'cities': ['上海', '杭州'], 'description': '构建流批平台',
         'requirements': '熟悉 Kafka'},
        {'job_id': 'j-1', 'title': '重复岗位', 'company': '合成公司'},
        {'encryptJobId': 'j-2', 'title': 'Agent 开发', 'city': '北京',
         'jd': '做 Agent 工具链', 'url': 'https://example.invalid/j/2'},
        {'title': '没有岗位 ID'},
    ]}}

    def handler(request):
        assert request.method == 'GET' and request.url.path == '/api/jobs'
        assert request.url.params['keyword'] == '数据'
        assert request.url.params['limit'] == '2'
        return httpx.Response(200, json=payload, headers={'content-type': 'application/json'})

    async def scenario():
        async with client_for(handler) as client:
            return await bosshunter.fetch_jobs('http://127.0.0.1:8686', '数据', 2, client)

    jobs = run(scenario())
    assert jobs.total == 3 and len(jobs.jobs) == 2
    first, second = jobs.jobs
    assert first.source_job_id == 'j-1' and first.title == '数据平台实习'
    assert first.company == '合成公司' and first.cities == ['上海', '杭州']
    assert second.source_job_id == 'j-2' and second.cities == ['北京']
    assert second.raw_text == '做 Agent 工具链'
    assert second.source_url == 'https://example.invalid/j/2'


def test_jobs_limit_is_bounded():
    for value in (0, 11, -1, True, 1.5):
        with pytest.raises(ValueError):
            run(bosshunter.fetch_jobs('http://127.0.0.1:8686', '', value))


def test_a_redirect_is_refused_not_followed():
    def handler(request):
        return httpx.Response(302, headers={'Location': 'http://127.0.0.1:9999/elsewhere'})

    async def scenario():
        async with client_for(handler) as client:
            await bosshunter.check_health('http://127.0.0.1:8686', client)

    with pytest.raises(ApiError) as caught:
        run(scenario())
    assert code_of(caught) == 'bosshunter_redirect_refused'


def test_an_oversized_response_is_refused_while_streaming():
    def handler(request):
        return httpx.Response(200, content=b'{}' * (bosshunter.MAX_BYTES // 2 + 1),
                              headers={'content-type': 'application/json'})

    async def scenario():
        async with client_for(handler) as client:
            await bosshunter.check_health('http://127.0.0.1:8686', client)

    with pytest.raises(ApiError) as caught:
        run(scenario())
    assert code_of(caught) == 'bosshunter_response_too_large'


def test_unreachable_and_malformed_payloads_have_stable_codes():
    def refused(request):
        raise httpx.ConnectError('refused', request=request)

    def malformed(request):
        return httpx.Response(200, text='{not json', headers={'content-type': 'application/json'})

    def not_json(request):
        return httpx.Response(200, text='<html/>', headers={'content-type': 'text/html'})

    for handler, expected in ((refused, 'bosshunter_unreachable'),
                              (malformed, 'bosshunter_invalid_payload'),
                              (not_json, 'bosshunter_invalid_payload')):
        async def scenario(handler=handler):
            async with client_for(handler) as client:
                await bosshunter.check_health('http://127.0.0.1:8686', client)
        with pytest.raises(ApiError) as caught:
            run(scenario())
        assert code_of(caught) == expected


def test_the_adapter_is_get_only():
    source = (__import__('pathlib').Path(bosshunter.__file__).read_text(encoding='utf-8'))
    assert 'client.post(' not in source and 'client.put(' not in source
    assert 'client.delete(' not in source and 'client.patch(' not in source
    assert not any(word in name for name in dir(bosshunter) for word in ('apply', 'submit'))
    assert bosshunter.CONNECTOR_ID == 'bosshunter-local'
    assert 'bosshunter-local' in CONNECTOR_INFO


@pytest.fixture
def policy_file(tmp_path, monkeypatch):
    path = tmp_path / 'agent-policy.json'
    monkeypatch.setenv('INTERVIEW_AGENT_POLICY_PATH', str(path))
    return path


@pytest.mark.postgres
def test_the_connector_is_off_until_enabled_and_only_checks_loopback(pg_settings, policy_file, monkeypatch):
    from test_postgres import client_for as api_client, signup

    with api_client(pg_settings[0]) as client:
        client.headers['Origin'] = pg_settings[0].origin
        signup(client)
        listing = client.get('/api/runtime/connectors').json()
        connector = next(item for item in listing['connectors']
                         if item['id'] == 'bosshunter-local')
        assert connector['enabled'] is False
        assert connector['base_url_settings']['base_url'] == settings.DEFAULT_BASE_URL
        assert connector['domains'] == ['127.0.0.1', 'localhost']

        disabled = client.post('/api/runtime/connectors/bosshunter/check')
        assert disabled.status_code == 409 and disabled.json()['code'] == 'connector_disabled'

        refused = client.put('/api/runtime/connectors/bosshunter/settings',
                             json={'base_url': 'http://203.0.113.10:8686'})
        assert refused.status_code == 400
        assert refused.json()['code'] == 'bosshunter_endpoint_not_loopback'

        saved = client.put('/api/runtime/connectors/bosshunter/settings',
                           json={'base_url': 'http://localhost:9876'})
        assert saved.status_code == 200
        assert next(item for item in saved.json()['connectors']
                    if item['id'] == 'bosshunter-local')['base_url_settings']['base_url'] == 'http://localhost:9876'
        stored = json.loads(settings.settings_path(policy_file).read_text(encoding='utf-8'))
        assert stored == {'base_url': 'http://localhost:9876'}

        enabled = client.put('/api/runtime/connectors/bosshunter-local', json={'enabled': True})
        assert enabled.status_code == 200
        assert json.loads(policy_file.read_text(encoding='utf-8'))['connectors'] == {
            'bosshunter-local': True}
        current = next(item for item in client.get('/api/runtime/connectors').json()['connectors']
                       if item['id'] == 'bosshunter-local')
        assert current['enabled'] is True

        calls = []

        async def fake(base_url, client=None):
            calls.append(base_url)
            return bosshunter.BossHunterHealth(base_url=base_url,
                                               observed_at=datetime.now(timezone.utc))
        monkeypatch.setattr(bosshunter, 'check_health', fake)
        checked = client.post('/api/runtime/connectors/bosshunter/check')
        assert checked.status_code == 200, checked.text
        assert checked.json()['status'] == 'ok'
        assert calls == ['http://localhost:9876']
