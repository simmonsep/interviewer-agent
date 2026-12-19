"""The Beta style reference is a local runtime setting: off by default, explicit, reversible."""
import json

import pytest

from interview_agent.desktop.agent_policy import runtime_style_mode

from test_postgres import pg_settings  # noqa: F401  (pytest fixture reuse)


@pytest.fixture
def policy_file(tmp_path, monkeypatch):
    path = tmp_path / 'agent-policy.json'
    monkeypatch.setenv('INTERVIEW_AGENT_POLICY_PATH', str(path))
    return path


def test_runtime_style_mode_is_explicit_only(policy_file):
    assert runtime_style_mode() is None
    policy_file.write_text('{"style_profile_mode":"on"}', encoding='utf-8')
    assert runtime_style_mode() == 'on'
    policy_file.write_text('{"style_profile_mode":"sometimes"}', encoding='utf-8')
    assert runtime_style_mode() is None
    policy_file.write_text('{"mode":"approve"}', encoding='utf-8')
    assert runtime_style_mode() is None


@pytest.mark.postgres
def test_style_profile_mode_is_off_by_default_and_persists(pg_settings, policy_file):
    from test_postgres import client_for, signup

    with client_for(pg_settings[0]) as client:
        client.headers['Origin'] = pg_settings[0].origin
        assert client.get('/api/runtime/agent-policy').status_code == 401
        signup(client)
        initial = client.get('/api/runtime/agent-policy').json()
        assert initial['style_profile_mode'] == 'off'
        assert [item['id'] for item in initial['style_profile_modes']] == ['off', 'shadow', 'on']
        assert '实验功能' in initial['style_profile_note']

        saved = client.put('/api/runtime/agent-policy', json={'style_profile_mode': 'shadow'})
        assert saved.status_code == 200
        assert saved.json()['style_profile_mode'] == 'shadow'
        assert json.loads(policy_file.read_text(encoding='utf-8'))['style_profile_mode'] == 'shadow'
        assert runtime_style_mode() == 'shadow'

        # A later, unrelated policy update keeps the saved style choice.
        client.put('/api/runtime/agent-policy', json={'mode': 'approve'})
        reloaded = client.get('/api/runtime/agent-policy').json()
        assert reloaded['style_profile_mode'] == 'shadow' and reloaded['mode'] == 'approve'

        refused = client.put('/api/runtime/agent-policy', json={'style_profile_mode': 'sometimes'})
        assert refused.status_code == 400
        assert refused.json()['code'] == 'agent_policy_style_mode_invalid'
        assert client.get('/api/runtime/agent-policy').json()['style_profile_mode'] == 'shadow'

        off = client.put('/api/runtime/agent-policy', json={'style_profile_mode': 'off'})
        assert off.json()['style_profile_mode'] == 'off' and runtime_style_mode() == 'off'
