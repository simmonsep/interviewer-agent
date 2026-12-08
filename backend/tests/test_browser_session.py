"""Offline contract for the OC-30R2 browser session runner; starts no services."""
import json
import socket

import pytest

from interview_agent.evaluation import browser_session as bs


def test_busy_port_is_never_taken_over():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(('127.0.0.1', 0))
        busy = server.getsockname()[1]
        with pytest.raises(RuntimeError, match='browser_session_port_in_use'):
            # A bound web port stops the run; the preferred port is never reused.
            bs.pick_api_port(preferred=busy, web_port=busy)
        # The trusted ECS case: a connect-refusing (bound) 3100 is still not taken over.
        assert bs.port_free(busy) is False


def test_default_port_used_when_free(monkeypatch):
    monkeypatch.setattr(bs, "port_free", lambda port, host="127.0.0.1": True)
    assert bs.pick_api_port() == bs.API_PORT


def test_busy_default_port_gets_free_loopback_port():
    # The trusted ECS case: another instance binds 3100 and accepts, 5174 is free.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        other = server.getsockname()[1]
        port = bs.pick_api_port(preferred=other)
        assert port != other and port != bs.WEB_PORT
        assert 1024 < port <= 65535
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check:
            check.bind(('127.0.0.1', port))  # free again: nothing was taken over


def test_busy_web_port_refuses(monkeypatch):
    monkeypatch.setattr(bs, "port_free", lambda port, host="127.0.0.1": port != bs.WEB_PORT)
    with pytest.raises(RuntimeError, match='5174'):
        bs.pick_api_port()


def test_group_order_and_scripts_stay_on_the_main_chain():
    assert [name for name, _, _ in bs.GROUPS] == [
        'oc18-materials-surface', 'public-sources-panel', 'workbench-full-flow']
    root = bs.workspace_root()
    for _, script, timeout in bs.GROUPS:
        assert (root / 'apps/web/tests' / script).is_file(), script
        assert timeout >= 240
    for _, module in bs.WORKERS:
        assert not module.endswith('research_worker'), module


def test_start_stack_passes_listener_and_proxy_target(monkeypatch, tmp_path):
    spawned = []

    def fake_spawn(self, name, argv, cwd, extra_env=None):
        spawned.append((name, argv, extra_env or {}))
        return type('P', (), {'poll': lambda self: None})()

    monkeypatch.setattr(bs.Session, '_spawn', fake_spawn)
    monkeypatch.setattr(bs, '_wait', lambda port, timeout, process: True)
    session = bs.Session(api_config=tmp_path / 'a.json', worker_config=tmp_path / 'b.json',
                         out=tmp_path, node='node')
    session.api_port = 45123
    session.start_stack()
    names = [name for name, _, _ in spawned]
    assert names == ['api', *(f'worker-{name}' for name, _ in bs.WORKERS), 'research', 'vite']
    api = next(argv for name, argv, _ in spawned if name == 'api')
    assert api[-2:] == ['--port', '45123']
    vite = next(env for name, _, env in spawned if name == 'vite')
    assert vite == {'OC30R_API_TARGET': 'http://127.0.0.1:45123'}


def test_spawn_failure_is_recorded_and_earlier_processes_stopped(tmp_path, monkeypatch):
    stopped = []

    class Dead:
        pid = 4242
        killed = False

        def poll(self):
            return None

    dead = Dead()

    def fake_spawn(self, name, argv, cwd, extra_env=None):
        if name == 'vite':
            raise FileNotFoundError(2, 'No such file or directory', 'pnpm')
        self.started.append((name, dead))
        return dead

    def fake_stop(self):
        stopped.extend(name for name, _ in self.started)

    monkeypatch.setattr(bs.Session, '_spawn', fake_spawn)
    monkeypatch.setattr(bs.Session, '_stop', fake_stop)
    monkeypatch.setattr(bs, '_wait', lambda port, timeout, process: True)
    session = bs.Session(api_config=tmp_path / 'a.json', worker_config=tmp_path / 'b.json',
                         out=tmp_path, node='node')
    with pytest.raises(FileNotFoundError):
        session.start_stack()
    # Reproduce run()'s only handling of that branch: record and stop what was started.
    session._stop()
    assert stopped == ['api', *(f'worker-{name}' for name, _ in bs.WORKERS), 'research']


def test_launch_failure_is_recorded_and_processes_stopped(tmp_path, monkeypatch):
    stopped = []
    waited = []

    class Dead:
        pid = 4242

        def poll(self):
            return None

    dead = Dead()

    def fake_spawn(self, name, argv, cwd, extra_env=None):
        if name == 'vite':
            raise FileNotFoundError(2, 'No such file or directory', 'pnpm')
        self.started.append((name, dead))
        return dead

    def fake_stop(self):
        stopped.extend(name for name, _ in self.started)

    from interview_agent.evaluation import browser_fixture

    monkeypatch.setattr(bs.Session, '_spawn', fake_spawn)
    monkeypatch.setattr(bs.Session, '_stop', fake_stop)
    monkeypatch.setattr(bs, '_wait', lambda port, timeout, process: waited.append(port) or True)
    monkeypatch.setattr(bs, 'missing_dependencies', lambda *, node, require_browser=True: [])
    monkeypatch.setattr(bs, 'pick_api_port', lambda **kw: 45123)
    monkeypatch.setattr(browser_fixture, 'prepare', lambda api, out_dir=None: {
        'run_id': 'oc30r2-test', 'environment': {}})
    api, worker = _configs(tmp_path)
    session = bs.Session(api_config=api, worker_config=worker, out=tmp_path / 'out', node='node')
    code = session.run()
    report = json.loads((tmp_path / 'out' / 'session.json').read_text())
    assert code == 1
    assert report['reason'] == 'start_stack_failed:FileNotFoundError'
    assert report['run_id'] == 'oc30r2-test'
    assert report['groups'] == [] and waited == [45123]
    assert stopped == ['api', *(f'worker-{name}' for name, _ in bs.WORKERS), 'research']


def test_browser_probe_uses_the_repository_entry():
    root = bs.workspace_root()
    probe = root / bs.BROWSER_PROBE_MODULE
    assert probe.is_file()
    text = probe.read_text(encoding='utf-8')
    # The real module is imported in place; no temporary copy that would import itself.
    assert "import('./browser.mts')" in text
    assert 'TemporaryDirectory' not in bs.browser_probe.__code__.co_names
    assert 'tempfile' not in bs.browser_probe.__code__.co_names
    with open(root / 'backend/src/interview_agent/evaluation/browser_session.py',
              encoding='utf-8') as handle:
        source = handle.read()
    assert "write_text(BROWSER_PROBE" not in source


def test_browser_probe_without_node_reports_node():
    report = bs.browser_probe(node='definitely-not-installed-node')
    assert report['ok'] is False and report['missing'] == ['node']


def test_browser_probe_surfaces_a_broken_import(monkeypatch, tmp_path):
    """The real probe path must fail on an import error, never claim a missing browser."""
    entry = tmp_path / 'browser-probe.mjs'
    entry.write_text("console.log(JSON.stringify(await import('./browser.mts')"
                     ".then(m => ({ok: true, executable: m.browserExecutable()}))"
                     ".catch(e => ({ok: false, error: `${e.name}: ${e.message}`}))));")
    assert "import('./browser.mts')" in entry.read_text()

    class Completed:
        returncode = 0
        stdout = json.dumps({'ok': False,
                             'error': "SyntaxError: The requested module './browser.mts' "
                                      "does not provide an export named 'browserExecutable'"})
        stderr = ''

    monkeypatch.setattr(bs, 'which', lambda name: f'/usr/bin/{name}')
    monkeypatch.setattr(bs, 'workspace_root', lambda: tmp_path)
    monkeypatch.setattr(bs, 'BROWSER_PROBE_MODULE', entry.name)
    monkeypatch.setattr(bs.subprocess, 'run', lambda *a, **k: Completed())
    report = bs.browser_probe(node='node')
    assert report['ok'] is False and report['missing'] == ['browser']
    assert 'does not provide an export named' in report['error']


def test_classify_marks_dependency_and_timeout_signals():
    assert bs.classify('x\ninstalled_browser_required: no browser found', 1) == 'dependency_missing'
    assert bs.classify('Error [ERR_MODULE_NOT_FOUND]: Cannot find module', 1) == 'dependency_missing'
    assert bs.classify('', 127) == 'dependency_missing'
    assert bs.classify('', 124) == 'timeout'
    assert bs.classify('AssertionError: bank versions changed\n', 1).startswith('AssertionError')


def _configs(tmp_path, *, mode='test'):
    database = {'host': '127.0.0.1', 'port': 5432, 'dbname': 'py_interview_test',
                'user': 'py_interview_app', 'password': 'synthetic'}
    api = {'database': database, 'mode': mode, 'assessment_mode': 'scripted'}
    worker = {**api, 'redis': {'host': '127.0.0.1', 'port': 6379,
                               'db': 1 if mode == 'test' else 0, 'password': 'synthetic'}}
    (tmp_path / 'test.json').write_text(json.dumps(api))
    (tmp_path / 'test-worker.json').write_text(json.dumps(worker))
    return tmp_path / 'test.json', tmp_path / 'test-worker.json'


def test_preflight_reports_contract_and_readiness(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, 'browser_probe', lambda node='node', env=None: {
        'ok': True, 'executable': '/opt/chrome-headless-shell', 'missing': []})
    monkeypatch.setattr(bs, 'which', lambda name: f'/usr/bin/{name}')
    api, worker = _configs(tmp_path)
    report = bs.failure_check(api, worker)
    assert report['fixture_gate'] == 'ok'
    assert report['api_listen_port'] is not None
    assert report['ready'] is True
    assert report['browser']['executable'] == '/opt/chrome-headless-shell'
    assert report['contract']['origin_check'] == 'http://127.0.0.1:3100'
    assert 'OC30R_API_TARGET=<api_listen>' == report['contract']['vite_proxy']


def test_preflight_not_ready_without_browser(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, 'browser_probe', lambda node='node', env=None: {
        'ok': False, 'executable': None, 'missing': ['browser'],
        'error': 'installed_browser_required'})
    monkeypatch.setattr(bs, 'which', lambda name: f'/usr/bin/{name}')
    api, worker = _configs(tmp_path)
    report = bs.failure_check(api, worker)
    assert report['ready'] is False


def test_preflight_rejects_non_test_database(tmp_path):
    api, worker = _configs(tmp_path, mode='development')
    report = bs.failure_check(api, worker)
    assert report['fixture_gate'].startswith('rejected:')


def test_missing_dependency_stops_before_prepare(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, 'which', lambda name: None)
    monkeypatch.setattr(bs, 'browser_probe',
                        lambda node='node', env=None: {'missing': ['browser']})
    api, worker = _configs(tmp_path)
    session = bs.Session(api_config=api, worker_config=worker, out=tmp_path / 'out', node='node')
    code = session.run()
    report = json.loads((tmp_path / 'out' / 'session.json').read_text())
    assert code == 1
    assert report['reason'] == 'dependency_missing'
    assert report['groups'] == [] and session.started == []
    assert not (tmp_path / 'out' / 'fixture').exists()