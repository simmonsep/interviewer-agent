"""Run the three OC-20 main-chain browser scripts against one isolated test stack.

``prepare`` creates synthetic accounts and one public fragment (in-process
``TestClient``, no server needed).  This entry starts only what the scripts need:
the product API, Vite and the Workers (``--provider scripted``), with the research
Worker taken from ``browser_fixture research-worker`` so runs are
``offline_fixture``.

Listener and origin are separate, following OC-26R2: ``Settings.origin`` stays the
fixed loopback origin ``http://127.0.0.1:3100`` (host allowlist and cookies), while the
test API may listen on a free alternative loopback port when the default one already
hosts another instance.  Vite proxies ``/api`` to that listener.  The entry never takes
over a listening port and stops only the processes it started.

    PYTHONPATH=backend/src python -m interview_agent.evaluation.browser_session \
        --api-config /path/test.json --worker-config /path/test-worker.json \
        --out .private/oc30-browser

Exit code is 0 only when all three groups pass.  A missing dependency or browser is
reported before any synthetic row is written, and every started process is stopped.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from shutil import which

SCHEMA = 'interview-browser-session-v1'
API_PORT = 3100
WEB_PORT = 5174
API_ORIGIN = f'http://127.0.0.1:{API_PORT}'
WEB_ORIGIN = f'http://127.0.0.1:{WEB_PORT}'
GROUPS = (
    ('oc18-materials-surface', 'oc18-materials-surface.mts', 420),
    ('public-sources-panel', 'public-sources-panel.mts', 240),
    ('workbench-full-flow', 'workbench-full-flow.mts', 900),
)
WORKERS = (
    ('career', 'interview_agent.career.worker'),
    ('materials', 'interview_agent.materials.worker'),
    ('interview_prep', 'interview_agent.interview_prep.worker'),
    ('interviews', 'interview_agent.interviews.worker'),
)
SCAN_ATTEMPTS = 64


def workspace_root():
    return Path(__file__).resolve().parents[4]


def listening(port, host='127.0.0.1'):
    """Whether something accepts connections on the port (connect, not bind)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((host, port)) == 0


def occupiable(port, host='127.0.0.1'):
    """Whether this loopback port can be bound now; catches a bind-only server too."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
        return True


def port_free(port, host='127.0.0.1'):
    return occupiable(port, host) and not listening(port, host)


def pick_api_port(*, preferred=API_PORT, web_port=WEB_PORT):
    """Prefer the loopback origin port; scan ephemeral loopback ports only if it is busy.

    A port that cannot be bound or already accepts connections is never used: the
    default one may host another project's instance.  A free port is found by binding
    127.0.0.1 itself, and the caller binds it again immediately.
    """
    if not port_free(web_port):
        raise RuntimeError(f'browser_session_port_in_use:{web_port}')
    if port_free(preferred):
        return preferred
    for _ in range(SCAN_ATTEMPTS):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        if port not in (preferred, web_port) and port_free(port):
            return port
    raise RuntimeError('browser_session_no_free_api_port')


def _wait(port, timeout, process):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        if listening(port):
            return True
        time.sleep(0.25)
    return False


def _tail(path, limit=4000):
    try:
        return Path(path).read_text(encoding='utf-8', errors='replace')[-limit:]
    except OSError:
        return ''


def missing_dependencies(*, node, require_browser=True):
    """Names of trusted tools whose absence must stop the run before anything starts."""
    missing = [name for name, found in (('node', which(node)), ('pnpm', which('pnpm')))
               if found is None]
    if require_browser:
        # The browser lookup comes from the scripts' own resolution, never a guess.
        if not missing:
            missing.extend(browser_probe(node=node)['missing'])
        else:
            missing.append('browser')
    return missing


class Session:
    def __init__(self, *, api_config, worker_config, out, node, timeout_scale=1.0):
        self.root = workspace_root()
        self.api_config = Path(api_config).resolve()
        self.worker_config = Path(worker_config).resolve()
        self.out = Path(out).resolve()
        self.node = node
        self.timeout_scale = timeout_scale
        self.started: list[tuple[str, subprocess.Popen]] = []
        self.results: list[dict] = []
        self.api_port = API_PORT
        self.api_listen = API_ORIGIN

    # -- processes -----------------------------------------------------------
    def _spawn(self, name, argv, cwd, extra_env=None):
        log = self.out / 'logs' / f'{name}.log'
        log.parent.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, 'PYTHONPATH': str(self.root / 'backend/src'),
               'PYTHONUNBUFFERED': '1', **(extra_env or {})}
        with open(log, 'ab') as handle:
            # Popen raises before a process exists and before it is tracked; run() turns
            # that into a recorded failure and stops whatever was started earlier.
            process = subprocess.Popen(argv, cwd=cwd, env=env, stdout=handle,
                                       stderr=subprocess.STDOUT, start_new_session=True)
        self.started.append((name, process))
        return process

    def _stop(self):
        for name, process in reversed(self.started):
            if process.poll() is not None:
                continue
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                continue
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)

    def _environment(self, fixture_env):
        env = dict(fixture_env)
        if not env.get('PLAYWRIGHT_EXECUTABLE_PATH'):
            override = os.environ.get('PLAYWRIGHT_EXECUTABLE_PATH', '').strip()
            if override:
                env['PLAYWRIGHT_EXECUTABLE_PATH'] = override
        return env

    # -- groups --------------------------------------------------------------
    def run_group(self, name, script, timeout, env):
        log = self.out / 'logs' / f'{name}.log'
        started = time.monotonic()
        try:
            completed = subprocess.run(
                [self.node, str(self.root / 'apps/web/tests' / script)],
                cwd=self.root, env=env, capture_output=True, text=True,
                timeout=timeout * self.timeout_scale)
            code, output = completed.returncode, completed.stdout + completed.stderr
        except subprocess.TimeoutExpired as error:
            code = 124
            output = (error.stdout or b'').decode(errors='replace') if isinstance(
                error.stdout, bytes) else (error.stdout or '')
            output += f'\ntimeout after {timeout * self.timeout_scale:.0f}s\n'
        except OSError as error:
            code, output = 127, f'launch_failed: {error}\n'
        log.write_text(output, encoding='utf-8')
        result = {'group': name, 'script': f'apps/web/tests/{script}', 'exit_code': code,
                  'seconds': round(time.monotonic() - started, 1),
                  'log': str(log), 'passed': code == 0}
        if code != 0:
            result['signal'] = classify(output, code)
        self.results.append(result)
        return result

    # -- stack ---------------------------------------------------------------
    def _clear_worker_queues(self):
        """Drop queue messages an earlier (or interrupted) run left for these workers.

        The workers consume one shared stream per role; a stale message would be
        processed instead of this run's job, which made the preparation never reach
        WAITING_FOR_USER. The streams are test-only infrastructure.
        """
        import redis as sync_redis

        from interview_agent.worker.config import WorkerSettings
        try:
            settings = WorkerSettings.load(self.worker_config)
            client = sync_redis.Redis(host=settings.redis.host, port=settings.redis.port,
                                      db=settings.redis.db,
                                      password=settings.redis.password.get_secret_value())
        except Exception:
            return  # cleanup is best effort: it must never prevent the stack from starting
        try:
            suffixes = ('', ':career', ':materials', ':preparations', ':interviews',
                        ':research', ':written', ':coding')
            client.delete(*(settings.stream + suffix for suffix in suffixes))
        except Exception:
            pass
        finally:
            client.close()

    def start_stack(self):
        self._clear_worker_queues()
        self.api_port = self.api_port or API_PORT
        self.api_listen = f'http://127.0.0.1:{self.api_port}'
        python = sys.executable
        api = self._spawn('api', [python, '-m', 'interview_agent.api',
                                  '--config', str(self.api_config), '--port',
                                  str(self.api_port)], self.root)
        if not _wait(self.api_port, 30, api):
            raise RuntimeError('browser_session_api_not_ready')
        for name, module in WORKERS:
            self._spawn(f'worker-{name}', [python, '-m', module, '--config',
                                           str(self.worker_config), '--provider', 'scripted'],
                        self.root)
        self._spawn('research', [python, '-m', 'interview_agent.evaluation.browser_fixture',
                                 'research-worker', '--worker-config', str(self.worker_config)],
                    self.root)
        vite = self._spawn('vite', ['pnpm', '--dir', 'apps/web', 'dev'], self.root,
                           {'OC30R_API_TARGET': self.api_listen})
        if not _wait(WEB_PORT, 60, vite):
            raise RuntimeError('browser_session_vite_not_ready')

    def run(self):
        from interview_agent.evaluation.browser_fixture import prepare, validate_fixture_settings
        from interview_agent.storage.config import Settings
        from interview_agent.worker.config import WorkerSettings

        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / 'logs').mkdir(exist_ok=True)
        api = Settings.load(self.api_config)
        worker = WorkerSettings.load(self.worker_config)
        validate_fixture_settings(api, worker)

        def finish(status, reason=None, error=None, run_id=None):
            report = {'schema': SCHEMA, 'status': status, 'reason': reason,
                      'api_origin': API_ORIGIN, 'api_listen': self.api_listen,
                      'browser_base': WEB_ORIGIN, 'run_id': run_id, 'groups': self.results}
            if error:
                report['error'] = error
            (self.out / 'session.json').write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            print(json.dumps({key: report[key] for key in report if key != 'groups'},
                             ensure_ascii=False))
            for result in self.results:
                print(json.dumps(result, ensure_ascii=False))
            return 0 if status == 'passed' else 1

        # Readiness before any write or spawn: a missing tool ends the run here.
        try:
            missing = missing_dependencies(node=self.node)
            self.api_port = pick_api_port()
        except RuntimeError as error:
            return finish('failed', str(error))
        if missing:
            return finish('failed', 'dependency_missing', error=', '.join(missing))

        # Prepares the two synthetic accounts and the public fragment through an in-process
        # TestClient; it needs the test PG/Redis up but no API server. On a missing database
        # the failure is reported here, before the browser is blamed. The startup message
        # (for example ``PoolTimeout`` after a refused 5432) is kept on disk.
        try:
            prepared = prepare(api, out_dir=self.out / 'fixture')
        except Exception as error:  # noqa: BLE001 - startup evidence, never a silent pass
            message = f'{type(error).__name__}: {str(error)[:400]}'
            (self.out / 'fixture-prepare.log').write_text(message + '\n', encoding='utf-8')
            return finish('failed', f'fixture_prepare_failed:{type(error).__name__}',
                          error=message)
        env = {**os.environ, **prepared['environment']}

        try:
            self.start_stack()
        except Exception as error:  # noqa: BLE001 - Popen/RuntimeError both need cleanup
            self._stop()
            (self.out / 'start-stack.log').write_text(
                f'{type(error).__name__}: {error}\n', encoding='utf-8')
            return finish('failed', f'start_stack_failed:{type(error).__name__}',
                          error=str(error)[:400], run_id=prepared['run_id'])

        group_env = self._environment(env)
        try:
            for name, script, timeout in GROUPS:
                result = self.run_group(name, script, timeout, group_env)
                if not result['passed']:
                    return finish('failed', f'group_failed:{name}',
                                  run_id=prepared['run_id'])
            return finish('passed', run_id=prepared['run_id'])
        finally:
            self._stop()


def classify(output, code):
    """A short, greppable signal for the trusted side; the full log stays on disk."""
    if code == 127:
        return 'dependency_missing'
    for marker in ('installed_browser_required', 'Cannot find module', 'ERR_MODULE_NOT_FOUND',
                   'command not found'):
        if marker in output:
            return 'dependency_missing'
    if code == 124:
        return 'timeout'
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for line in reversed(lines):
        if any(token in line for token in ('Error', 'AssertionError', 'assert', 'failed')):
            return line[:240]
    return lines[-1][:240] if lines else f'exit_{code}'


# One real probe of the repository's browser module: no temporary copy, no browser launch.
BROWSER_PROBE_MODULE = 'apps/web/tests/browser-probe.mjs'


def browser_probe(*, node='node', env=None):
    """Ask the scripts' own lookup which browser it would use; never launches one.

    The probe imports ``apps/web/tests/browser.mts`` in place.  A temporary script that
    imports its own name cannot re-export the real module and would report a false
    dependency error even when a browser is installed.
    """
    if not which(node):
        return {'ok': False, 'executable': None, 'missing': ['node'],
                'error': 'node not found'}
    root = workspace_root()
    probe = root / BROWSER_PROBE_MODULE
    if not probe.is_file():
        return {'ok': False, 'executable': None, 'missing': ['browser'],
                'error': f'{BROWSER_PROBE_MODULE} missing'}
    try:
        completed = subprocess.run([node, str(probe)], capture_output=True, text=True,
                                   timeout=60, cwd=root, env={**os.environ, **(env or {})})
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'ok': False, 'executable': None, 'missing': ['playwright'],
                'error': f'{type(error).__name__}: {error}'}
    lines = [line for line in completed.stdout.strip().splitlines() if line.startswith('{')]
    if completed.returncode != 0 or not lines:
        return {'ok': False, 'executable': None, 'missing': ['playwright'],
                'error': (completed.stderr or completed.stdout).strip()[-400:]}
    found = json.loads(lines[-1])
    if not found.get('ok'):
        return {'ok': False, 'executable': None, 'missing': ['browser'],
                'error': found.get('error')}
    return {'ok': True, 'executable': found.get('executable'), 'missing': []}


def failure_check(api_config, worker_config, *, node='node'):
    """Read-only report: ports, fixture gate, tools, browser lookup; starts nothing."""
    from interview_agent.evaluation.browser_fixture import validate_fixture_settings
    from interview_agent.storage.config import Settings
    from interview_agent.worker.config import WorkerSettings

    report = {'schema': SCHEMA, 'api_origin': API_ORIGIN, 'browser_base': WEB_ORIGIN}
    try:
        api = Settings.load(api_config)
        worker = WorkerSettings.load(worker_config)
        validate_fixture_settings(api, worker)
        report['fixture_gate'] = 'ok'
    except (OSError, ValueError) as error:
        api = None
        report['fixture_gate'] = f'rejected:{error}'
    try:
        report['api_listen_port'] = pick_api_port()
        report['ports'] = {str(port): ('free' if port_free(port) else 'in_use')
                           for port in (API_PORT, WEB_PORT)}
    except RuntimeError as error:
        report['ports'] = {str(port): ('free' if port_free(port) else 'in_use')
                           for port in (API_PORT, WEB_PORT)}
        report['api_listen_port'] = None
        report['ports_error'] = str(error)
    for tool in ('node', 'pnpm'):
        report[tool] = which(tool) or 'missing'
    report['browser'] = browser_probe(node=node)
    report['playwright_override'] = os.environ.get('PLAYWRIGHT_EXECUTABLE_PATH') or None
    report['playwright_browsers_path'] = os.environ.get('PLAYWRIGHT_BROWSERS_PATH') or None
    report['ready'] = (report.get('fixture_gate') == 'ok'
                       and bool(report.get('api_listen_port'))
                       and report['node'] != 'missing' and report['pnpm'] != 'missing'
                       and report['browser']['ok'])
    report['contract'] = {
        'groups': [name for name, _, _ in GROUPS],
        'env': ['SELECTED_JOB_FIXTURE', 'PUBLIC_SOURCES_BASE', 'PUBLIC_SOURCES_EMAIL',
                'PUBLIC_SOURCES_PASSWORD', 'OC18_BASE', 'OC18_OUTPUT'],
        'processes': ['interview_agent.api --port <api_listen_port>',
                      *(module for _, module in WORKERS),
                      'browser_fixture research-worker', 'pnpm --dir apps/web dev'],
        'vite_proxy': 'OC30R_API_TARGET=<api_listen>',
        'origin_check': (api.origin if api is not None else None),
    }
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api-config', type=Path, required=True)
    parser.add_argument('--worker-config', type=Path, required=True)
    parser.add_argument('--out', type=Path, default=Path('.private/oc30-browser'))
    parser.add_argument('--node', default='node', help='node binary for the .mts scripts')
    parser.add_argument('--timeout-scale', type=float, default=1.0,
                        help='multiply per-group timeouts for a slower machine')
    parser.add_argument('--preflight', action='store_true',
                        help='read-only report (ports, tools, browser); starts nothing')
    args = parser.parse_args(argv)

    if args.preflight:
        print(json.dumps(failure_check(args.api_config, args.worker_config, node=args.node),
                         ensure_ascii=False, indent=2))
        return 0
    session = Session(api_config=args.api_config, worker_config=args.worker_config,
                      out=args.out, node=args.node, timeout_scale=args.timeout_scale)
    return session.run()


if __name__ == '__main__':
    raise SystemExit(main())