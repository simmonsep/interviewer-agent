"""Read-only resource preflight for the OC-31 baseline; starts no service and writes no DB row.

The formal load run happens later on the trusted ECS under a separate schedule.  This entry
only answers ``can this host host the run now?`` and records the limits a schedule must plan
around:

    PYTHONPATH=backend/src python -m interview_agent.evaluation.baseline_preflight \
        --api-config /path/test.json --worker-config /path/test-worker.json \
        --out .private/oc31-preflight

The report is JSON on stdout and under ``--out``.  Nothing is probed against the product API;
``--ports 3100,5432,6379`` are only connect-checked on loopback to show whether the test
services are up.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import shutil
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = 'interview-baseline-preflight-v1'
LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1', '0.0.0.0'}

# Planning limits for the shared ECS.  They bound scheduling, not the product: a run that
# crosses a stop condition (section 5 of the handoff) ends even if a limit is not reached.
LIMITS = {
    'loopback_only': True,
    'no_extra_machine': True,
    'api_listener': 'ephemeral loopback (never the occupied 3100 product instance)',
    'web_listener': 5174,
    'redis_db': 1,
    'database': 'py_interview_test',
    'provider': 'scripted',
    'search': 'disabled (synthetic sources only)',
    'max_http_sessions_per_tier': 16,
    'max_worker_arms_per_round': 2,
    'max_questions_per_session': 2,
    'sample_size': 'small (bottleneck location only; no capacity claim)',
}

STOP_CONDITIONS = [
    'queue keeps growing: backlog not draining between tiers',
    'business reconciliation fails: sessions/runs/events disagree or duplicate answers appear',
    'duplicate submission is not exactly one 202 or 409 with a single business result',
    'environment error: PG/Redis/API/Worker error, non-loopback target, port taken',
    'memory pressure: available memory below 10% or swap in use',
    'EventFlow or the live 3100 service is affected',
]


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def _database(config):
    return getattr(config, 'database', config)


def memory_bytes():
    """(total, available) on Linux; None where /proc is unavailable (non-Linux)."""
    try:
        fields = {}
        for line in Path('/proc/meminfo').read_text(encoding='utf-8').splitlines():
            key, _, rest = line.partition(':')
            fields[key] = int(rest.split()[0]) * 1024
        return fields.get('MemTotal'), fields.get('MemAvailable')
    except (OSError, ValueError, IndexError):
        return None


def swap_bytes():
    try:
        fields = {}
        for line in Path('/proc/meminfo').read_text(encoding='utf-8').splitlines():
            key, _, rest = line.partition(':')
            if key in ('SwapTotal', 'SwapFree'):
                fields[key] = int(rest.split()[0]) * 1024
        return {'total': fields.get('SwapTotal'), 'free': fields.get('SwapFree')}
    except (OSError, ValueError, IndexError):
        return None


def cpu_count():
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count()


def port_open(port, host='127.0.0.1', timeout=0.5):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(timeout)
        return probe.connect_ex((host, port)) == 0


def port_free(port, host='127.0.0.1'):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
        return True


def enforce_limits(api=None, worker=None):
    """Configs must be the isolated test pair; reject anything else before a run."""
    if api is None or worker is None:
        return
    if api.mode != 'test':
        raise ValueError('baseline_requires_test_mode')
    if _database(api).dbname != 'py_interview_test' or _database(worker).dbname != 'py_interview_test':
        raise ValueError('baseline_requires_py_interview_test')
    origin = str(api.origin)
    host = origin.split('//')[-1].split(':')[0].split('/')[0]
    if host not in LOOPBACK_HOSTS:
        raise ValueError('baseline_requires_loopback_origin')
    if worker.redis.db != 1:
        raise ValueError('baseline_requires_test_redis_db_1')


def _tools():
    wanted = ('node', 'pnpm', 'npm', 'pidstat', 'ss', 'ps', 'free', 'nproc')
    return {name: (shutil.which(name) or 'missing') for name in wanted}


def _limits(*, process_rss_mb):
    """Soft per-process caps for a planning pass; recorded, not enforced by this entry."""
    return {
        'api_rss_mb': 600,
        'worker_rss_mb': 400,
        'benchmark_process_rss_mb': 1200,
        'observed_benchmark_harness_rss_mb': process_rss_mb,
        'sample_interval_seconds': 1,
        'sample_sources': {
            'pid_cpu_rss': 'pidstat -u -r -p <pid> 1 (ps -o pid,pcpu,rss,cputime as fallback)',
            # PostgreSQL 18.6 has no pg_stat_get_backend_rss_kb.  Connection state comes
            # from pg_stat_activity and transaction counters from pg_stat_database, as two
            # queries (OC-32R); PG memory stays container/process level, never per DB.
            'pg': "SELECT count(*) AS backends, count(*) FILTER (WHERE state='active') "
                  "AS active FROM pg_stat_activity WHERE datname='py_interview_test'",
            'pg_transactions': "SELECT xact_commit, xact_rollback, tup_inserted, "
                               "tup_updated, tup_deleted FROM pg_stat_database "
                               "WHERE datname='py_interview_test'",
            'pg_connections': 'connections built by the pool and harness from the test '
                              'config; process scope, not per query',
            'pg_memory': 'container or process level (for example docker stats --no-stream '
                         'or the postgres pid RSS); documented as instance scope, not per DB',
            # Redis DB 1 queue sampling comes from the test config; INFO MEMORY is the
            # whole instance and must not be reported as a DB 1 number.
            'redis': 'redis-cli -n 1 (from the test worker config) XLEN/XPENDING on the '
                     'queue stream; XINFO STREAM for last-generated-id growth',
            'redis_memory': 'redis-cli INFO MEMORY is instance level; never attributed '
                            'to DB 1',
        },
    }


def preflight(*, api_config=None, worker_config=None, node='node', ports=(3100, 5432, 6379),
              out=None):
    """Build the read-only report; never starts a service, never writes a row."""
    report = {
        'schema': SCHEMA,
        'generated_at': now_iso(),
        'host': {
            'platform': platform.platform(),
            'python': sys.version.split()[0],
            'cpus': cpu_count(),
            'memory_bytes': memory_bytes(),
            'swap': swap_bytes(),
            'ulimit_nofile': _nofile(),
        },
        'tools': _tools(),
        'limits': LIMITS,
        'stop_conditions': STOP_CONDITIONS,
        'ports': {str(port): ('open' if port_open(int(port)) else 'closed') for port in ports},
        'web_port_5174': 'free' if port_free(5174) else 'in_use',
    }
    try:
        from interview_agent.storage.config import Settings
        from interview_agent.worker.config import WorkerSettings

        api = Settings.load(Path(api_config)) if api_config else None
        worker = WorkerSettings.load(Path(worker_config)) if worker_config else None
        enforce_limits(api, worker)
        report['fixture_gate'] = 'ok'
        report['config'] = {
            'mode': api.mode if api else None,
            'origin': str(api.origin) if api else None,
            'database': _database(api).dbname if api else None,
            'redis_db': worker.redis.db if worker else None,
        }
    except (OSError, ValueError) as error:
        report['fixture_gate'] = f'rejected:{error}'
        report['config'] = None
    if node and shutil.which(node):
        from interview_agent.evaluation.browser_session import browser_probe

        report['browser'] = browser_probe(node=node)
    else:
        report['browser'] = {'ok': False, 'missing': ['node'], 'error': 'node not found'}
    total, available = memory_bytes() or (None, None)
    report['headroom'] = {
        'available_mb': None if available is None else round(available / 1024),
        'available_fraction': None if not total else round(available / total, 3),
        'low_memory': available is not None and total is not None and available / total < 0.10,
    }
    report['limits']['rss'] = _limits(process_rss_mb=round(
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024))
    report['ready'] = (report['fixture_gate'] == 'ok'
                       and report['web_port_5174'] == 'free'
                       and not report['headroom']['low_memory'])
    if out:
        target = Path(out)
        target.mkdir(parents=True, exist_ok=True)
        (target / 'preflight.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return report


def _nofile():
    try:
        return resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    except (AttributeError, OSError):
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api-config', type=Path)
    parser.add_argument('--worker-config', type=Path)
    parser.add_argument('--node', default='node')
    parser.add_argument('--ports', default='3100,5432,6379',
                        help='comma-separated loopback ports to connect-check (read-only)')
    parser.add_argument('--out', type=Path)
    args = parser.parse_args(argv)
    ports = tuple(int(item) for item in args.ports.split(',') if item.strip())
    report = preflight(api_config=args.api_config, worker_config=args.worker_config,
                       node=args.node, ports=ports, out=args.out)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
