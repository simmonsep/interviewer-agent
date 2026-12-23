"""Loopback-only local models, personal timeout/cap guard rails and the unchanged defaults."""
import asyncio
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from interview_agent.billing.config import DEFAULT_LIVE_POLICY, LivePolicy, default_policy

from test_postgres import pg_settings, query  # noqa: F401  (pytest fixtures)


def policy(**changes):
    return {**DEFAULT_LIVE_POLICY, **changes}


@pytest.mark.parametrize('endpoint', [
    'https://api.deepseek.com/chat/completions',
    'http://127.0.0.1:11434/v1/chat/completions',
    'http://localhost:11434/v1/chat/completions',
    'http://[::1]:11434/v1/chat/completions',
])
def test_loopback_http_and_public_https_are_accepted(endpoint):
    assert LivePolicy.model_validate(policy(endpoint=endpoint)).endpoint == endpoint


@pytest.mark.parametrize('endpoint', [
    'http://api.deepseek.com/chat/completions',
    'http://10.0.0.5:11434/v1/chat/completions',
    'http://192.168.1.9:11434/chat/completions',
    'http://169.254.169.254/latest/chat/completions',
    'http://0.0.0.0:11434/chat/completions',
    'http://127.0.0.1:11434/v1/chat',
    'file:///etc/passwd/chat/completions',
])
def test_non_loopback_http_and_wrong_paths_are_refused(endpoint):
    with pytest.raises(ValidationError):
        LivePolicy.model_validate(policy(endpoint=endpoint))


def test_timeout_is_bounded_and_the_default_policy_is_unchanged():
    assert LivePolicy.model_validate(policy(timeout_seconds=15)).timeout_seconds == 15
    assert LivePolicy.model_validate(policy(timeout_seconds=300)).timeout_seconds == 300
    assert LivePolicy.model_validate(policy()).timeout_seconds == 45
    for bad in (14, 301, 'soon'):
        with pytest.raises(ValidationError):
            LivePolicy.model_validate(policy(timeout_seconds=bad))
    # The digest contract depends on the exact default document.
    assert default_policy().model_dump(mode='json') == DEFAULT_LIVE_POLICY
    assert DEFAULT_LIVE_POLICY['timeout_seconds'] == 45


def test_with_model_settings_applies_the_saved_timeout_and_keeps_loopback():
    local = default_policy().with_model_settings(
        {'base_url': 'http://127.0.0.1:11434/v1', 'model': 'llama3.1', 'timeout_seconds': 180})
    assert local.endpoint == 'http://127.0.0.1:11434/v1/chat/completions'
    assert local.timeout_seconds == 180 and local.model == 'llama3.1'
    clamped = default_policy().with_model_settings(
        {'base_url': 'https://api.deepseek.com', 'model': 'deepseek-chat', 'timeout_seconds': 9999})
    assert clamped.timeout_seconds == 300


@pytest.mark.postgres
def test_ollama_keyless_save_probe_and_personal_cap(pg_settings, tmp_path, monkeypatch):
    import interview_agent.model_settings.routes as routes
    from test_desktop_live_settings import client_for_model
    from test_postgres import signup

    monkeypatch.setenv('INTERVIEW_KEY_VAULT', 'off')
    seen = {}

    async def fake_probe(*, base_url, model, key):
        seen.update(base_url=base_url, model=model, key=key)
        return {'base_url': base_url, 'model': model, 'latency_ms': 3, 'reply_preview': '好的'}

    monkeypatch.setattr(routes, 'probe', fake_probe)
    model = tmp_path / 'model.json'
    with client_for_model(pg_settings[0], model) as client:
        client.headers['Origin'] = pg_settings[0].origin
        signup(client)
        # A local model needs no key, and the cap may exceed the 2 CNY development value.
        saved = client.put('/api/runtime/model-settings', json={
            'provider': 'ollama', 'base_url': 'http://127.0.0.1:11434/v1',
            'model': 'llama3.1', 'api_key': '', 'enabled': True, 'live_cap_cny': 5,
            'personal_cap_cny': 10, 'timeout_seconds': 120})
        assert saved.status_code == 200, saved.text
        shown = client.get('/api/runtime/model-settings').json()
        assert shown['timeout_seconds'] == 120 and shown['personal_cap_cny'] == 10
        authorization = shown['live_authorization']
        row = query(pg_settings[1], 'SELECT max_nano FROM app.model_authorizations WHERE id=%s',
                    (authorization,))[0]
        assert row['max_nano'] == 5_000_000_000  # the personal cap, not the 2 CNY test value
        checked = client.post('/api/runtime/model-settings/test', json={})
        assert checked.status_code == 200 and checked.json()['ok'] is True
        assert seen['base_url'] == 'http://127.0.0.1:11434/v1' and seen['key'] == 'ollama'

        # A public provider still requires a key.
        refused = client.put('/api/runtime/model-settings', json={
            'provider': 'deepseek', 'base_url': 'https://api.deepseek.com',
            'model': 'deepseek-chat', 'api_key': '', 'enabled': True, 'live_cap_cny': 1,
            'personal_cap_cny': 2})
        assert refused.status_code == 400
        assert refused.json()['code'] == 'model_settings_incomplete'

        above = client.put('/api/runtime/model-settings', json={
            'provider': 'ollama', 'base_url': 'http://127.0.0.1:11434/v1',
            'model': 'llama3.1', 'api_key': '', 'enabled': True, 'live_cap_cny': 5,
            'personal_cap_cny': 2})
        assert above.status_code == 400
        assert above.json()['code'] == 'model_cap_above_personal_limit'

        short = client.put('/api/runtime/model-settings', json={
            'provider': 'ollama', 'base_url': 'http://127.0.0.1:11434/v1',
            'model': 'llama3.1', 'api_key': '', 'enabled': True, 'live_cap_cny': 1,
            'personal_cap_cny': 2, 'timeout_seconds': 14})
        assert short.status_code in (400, 422)
    query(pg_settings[1], 'DELETE FROM app.model_authorizations WHERE id=%s RETURNING id',
          (authorization,))
