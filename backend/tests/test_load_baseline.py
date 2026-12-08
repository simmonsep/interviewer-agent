"""OC-32 execution preparation: plan, gates, shell exit codes and no-promotion proof.

Everything here runs without PG, Redis, Node or a launch-proof of its own:

* the command plan names the real entries, the tier order and the stop conditions;
* the HTTP/Worker gates are fed synthetic report JSON (the shape the probes write) so a
  failed or unreadable tier is proven not to promote;
* the shell wrapper is run with a real ``bash`` (if present) under a failing ``python``
  stub to prove the probe's own exit code is kept and no next tier starts;
* the PostgreSQL sampling SQL no longer names ``pg_stat_get_backend_rss_kb`` (absent on
  18.6) and per-database memory is described as instance level.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from interview_agent.evaluation import baseline_preflight as bp
from interview_agent.evaluation import load_baseline as lb

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'docs/records/opencode-sandbox/oc32-run-load.sh'


# ------------------------------------------------------------------- plan and limits


def test_plan_runs_worker_then_http_4_8_16_with_duplicate_on():
    plan = lb.plan(api_config='/p/test.json', worker_config='/p/test-worker.json',
                   launch_proof='/p/launch-proof.json', out='/p/out')
    ids = [step['id'] for step in plan['steps']]
    assert ids == ['proof', 'preflight', 'snapshot', 'worker-benchmark',
                   'http-4', 'http-8', 'http-16']
    worker = ' '.join(plan['steps'][3]['command'])
    assert '--sessions 4' in worker and '--max-questions 2' in worker
    assert '--workers 1 2' in worker
    for tier in plan['http_tiers']:
        command = ' '.join(tier['command'])
        assert f"--sessions {tier['tier']} " in command
        assert '--rounds 1 --max-questions 1' in command
        assert '--skip-duplicate' not in command
        assert tier['out'].endswith(f"http-{tier['tier']}")
    assert plan['limits']['first_round_resident_upper_mb'] == 2200
    assert plan['limits']['harness_rss_mb'] == 1200
    assert plan['window_minutes'] == {'expected': '10-16', 'reserved': 20}
    assert all(tool in plan['not_readiness_gates'] for tool in ('vite', 'chromium'))
    assert any('3100' in item for item in plan['stop_conditions'])


def test_sampling_sql_avoids_the_missing_function_and_instance_level_redis():
    limits = dict(bp.LIMITS)
    data = bp._limits(process_rss_mb=100)
    sources = json.dumps(data['sample_sources'])
    assert 'pg_stat_get_backend_rss_kb' not in sources
    assert 'pg_stat_activity' in sources and 'xact_commit' in sources
    assert 'INFO MEMORY' in sources and 'instance' in sources.lower()
    assert 'pg_memory' in data['sample_sources'] and 'redis_memory' in data['sample_sources']
    assert 'pidstat' in sources
    assert limits['max_http_sessions_per_tier'] == 16


# ----------------------------------------------------------------------- tier gating


EXPECTED_RUNTIME = {'mode': 'test', 'database': 'py_interview_test', 'redis_db': 1,
                    'assessment_mode': 'scripted', 'provider': 'scripted',
                    'transport': 'http'}
REAL_RUNTIME = {'expected': EXPECTED_RUNTIME,
                'verified': {**EXPECTED_RUNTIME, 'origin': 'http://127.0.0.1:3100'}}


def _worker_report(**overrides):
    arm = {'workers': 1, 'checks': {'all_runs_succeeded': True, 'all_waves_drained': True},
           'waves': [{'name': 'cold_start', 'queue_pending_after': 0,
                      'stream_length_after': 4, 'stalled': False},
                     {'name': 'warm_after_answer_1', 'queue_pending_after': 0,
                      'stream_length_after': 4, 'stalled': False}],
           'summary': {}}
    report = {
        'schema': 'interview-runtime-benchmark-v1',
        'scenario': {'sessions': 4, 'max_questions': 2},
        'environment': {'api_mode': 'test', 'worker_mode': 'test',
                        'database': 'py_interview_test', 'redis_db': 1},
        'model': {'provider': 'scripted', 'live_http_calls': 0},
        'arms': [dict(arm), {**arm, 'workers': 2}],
        'checks': {'same_scenario_all_arms': True, 'all_arm_checks_passed': True},
    }
    report.update(overrides)
    return report


def _http_report(sessions=4, **overrides):
    report = {
        'schema': 'interview-http-concurrency-v1',
        'target': {'base_url': 'http://127.0.0.1:41000', 'loopback': True,
                   'sessions': sessions, 'rounds': 1, 'max_questions': 1},
        'runtime': {'controlled': True, 'simulated': False,
                    **REAL_RUNTIME},
        'model': {'live_http_calls': 0},
        'rounds': [{'round': 1, 'passed': True, 'timeouts': 0,
                    'environment_failures': 0, 'conflicts': 0}],
        'duplicate': {'passed': True, 'submit_statuses': [202, 409]},
        'checks': {'passed': True},
    }
    report.update(overrides)
    return report


def _snapshot(available=3994, total=7526, swap=0, start=0):
    return {'memory_total_mib': total, 'available_mib': available,
            'swap_used_mib': swap, 'swap_used_mib_start': start}


def test_healthy_worker_and_http_reports_pass():
    assert lb.worker_gate(_worker_report(), snapshot=_snapshot(),
                          exit_code=0)['status'] == 'PASS'
    for sessions in (4, 8, 16):
        assert lb.tier_gate(_http_report(sessions), snapshot=_snapshot(),
                            sessions=sessions, exit_code=0)['status'] == 'PASS'


@pytest.mark.parametrize('report_kwargs,reason', [
    ({'checks': {'same_scenario_all_arms': True, 'all_arm_checks_passed': False}},
     'failed_arm'),
    ({'arms': [{'workers': 1, 'checks': {'all_waves_drained': False}}]},
     'missing_or_failed_arm'),
    ({'model': {'provider': 'scripted', 'live_http_calls': 3}}, 'live_model_call'),
])
def test_worker_failures_do_not_pass(report_kwargs, reason):
    decision = lb.worker_gate(_worker_report(**report_kwargs), snapshot=_snapshot(),
                              exit_code=0)
    assert decision['status'] == 'FAIL', reason
    assert decision['more_samples_needed'] is True


def test_worker_low_memory_or_swap_growth_fails():
    assert lb.worker_gate(_worker_report(), snapshot=_snapshot(available=700),
                          exit_code=0)['status'] == 'FAIL'
    assert lb.worker_gate(_worker_report(), snapshot=_snapshot(swap=64, start=0),
                          exit_code=0)['status'] == 'FAIL'


def test_worker_rss_over_limit_fails():
    role = {'api': 620, 'worker': 300, 'harness': 900}
    assert lb.worker_gate(_worker_report(), snapshot=_snapshot(), role_rss_mb=role,
                          exit_code=0)['status'] == 'FAIL'
    role = {'api': 500, 'worker': 300, 'harness': 900}
    assert lb.worker_gate(_worker_report(), snapshot=_snapshot(), role_rss_mb=role,
                          exit_code=0)['status'] == 'PASS'


@pytest.mark.parametrize('report,reason', [
    (_http_report(duplicate={'passed': False}), 'duplicate_not_exactly_once'),
    (_http_report(rounds=[{'round': 1, 'passed': False, 'timeouts': 1,
                           'environment_failures': 0, 'conflicts': 0}]), 'timeout'),
    (_http_report(runtime={'controlled': True, 'simulated': True, **REAL_RUNTIME}),
     'simulated'),
    (_http_report(runtime={'controlled': True, 'simulated': False,
                           'expected': REAL_RUNTIME['expected'],
                           'verified': {**REAL_RUNTIME['verified'], 'database': 'other'}}),
     'runtime_drift'),
    (_http_report(target={'loopback': False, 'sessions': 8, 'rounds': 1,
                          'max_questions': 1}), 'non_loopback'),
])
def test_http_tier_failures_stop_promotion(report, reason):
    decision = lb.next_tier_decision('http-4', report=report, snapshot=_snapshot(),
                                     sessions=report['target'].get('sessions'), exit_code=0)
    assert decision['gate']['status'] == 'FAIL', reason
    assert decision['next_tier_allowed'] is False


def test_sessions_mismatch_and_missing_snapshot_do_not_pass():
    decision = lb.tier_gate(_http_report(4), snapshot=_snapshot(), sessions=8, exit_code=0)
    assert decision['status'] == 'FAIL'
    unknown = lb.tier_gate(_http_report(4), snapshot=None, sessions=4, exit_code=0)
    assert unknown['status'] == 'UNKNOWN'
    assert unknown['more_samples_needed'] is True


def test_runner_error_is_a_failure_and_pass_needs_drain():
    failed = lb.next_tier_decision('http-4', report=None, snapshot=_snapshot(),
                                   error='exit=1', exit_code=1)
    assert failed['gate']['status'] == 'FAIL' and failed['next_tier_allowed'] is False
    ok = lb.next_tier_decision('http-4', report=_http_report(4), snapshot=_snapshot(),
                               sessions=4, exit_code=0)
    assert ok['next_tier_allowed'] is True
    # HTTP rounds carry no queue sample: business completion is not called a drain.
    assert ok['queue_drain'] == 'unknown' and ok['queue_evidence'] == 'none'


def test_gate_exit_codes_never_let_unknown_promote(tmp_path, monkeypatch, capsys):
    reports = {'PASS': _http_report(4), 'UNKNOWN': _http_report(4), 'FAIL': _http_report(4)}
    snapshots = {'PASS': {'memory_total_mib': 7526, 'available_mib': 3994,
                          'swap_used_mib': 0, 'swap_used_mib_start': 0},
                 'UNKNOWN': None, 'FAIL': _snapshot(available=100)}
    for status, code in (('PASS', 0), ('UNKNOWN', 2), ('FAIL', 1)):
        path = tmp_path / f'{status}.json'
        path.write_text(json.dumps(reports[status]), encoding='utf-8')
        args = ['gate', '--kind', 'http', '--report', str(path), '--sessions', '4',
                '--exit', '0', '--json']
        if snapshots[status]:
            snap = tmp_path / f'{status}-snap.json'
            snap.write_text(json.dumps(snapshots[status]), encoding='utf-8')
            args += ['--snapshot', str(snap)]
        assert lb.main(args) == code, status
        assert json.loads(capsys.readouterr().out)['status'] == status


# ------------------------------------------------------------------- proof binding


def test_proof_check_rejects_a_foreign_pair(tmp_path):
    proof = {'schema': 'interview-http-concurrency-launch-proof-v1', 'run_id': 'r',
             'base_url': 'http://127.0.0.1:3100',
             'api_config_path': '/elsewhere/test.json',
             'worker_config_path': '/elsewhere/test-worker.json',
             'verified_runtime': {'controlled': True}}
    result = lb.proof_check(proof, api_config=str(tmp_path / 'test.json'),
                            worker_config=str(tmp_path / 'test-worker.json'))
    assert result['status'] == 'FAIL'
    assert 'api_config_path:mismatch' in result['reasons']


def test_proof_check_without_base_url_fails():
    result = lb.proof_check({'api_config_path': '/a', 'worker_config_path': '/b'},
                            api_config='/a', worker_config='/b')
    assert result['status'] == 'FAIL'
    assert 'base_url:missing' in result['reasons']


# ------------------------------------------------------------------ shell exit codes


STUB_BODY = '''#!/usr/bin/env bash
# Stand-in for `python -m <module>`; decides by module name.
case "$*" in
  *"baseline_preflight"*)
    printf 'stub preflight ok\n' ;;
  *"load_baseline snapshot"*)
    out=""; while [ "$#" -gt 0 ]; do if [ "$1" = "--out" ]; then out=$2; shift; fi; shift; done
    mkdir -p "$out"
    printf '{"memory_total_mib": 7526, "available_mib": 3994, "swap_used_mib": 0, "swap_used_mib_start": 0}\\n' >"$out/snapshot.json" ;;
  *"load_baseline gate"*)
    printf '{"status": "FAIL", "reasons": ["stub"]}\\n'; exit 1 ;;
  *"baseline_preflight"*)
    printf 'stub preflight ok\\n' ;;
  *"interview_worker_benchmark"*)
    printf 'stub worker wrote no report\\n'; exit 7 ;;
  *) printf 'stub %s\\n' "$*" ;;
esac
'''


def _run_shell(tmp_path, *, worker_exit_probe=True):
    bash = shutil.which('bash')
    if bash is None:
        pytest.skip('bash not installed in this sandbox')
    stub = tmp_path / 'bin' / 'python'
    stub.parent.mkdir()
    stub.write_text(STUB_BODY, encoding='utf-8')
    stub.chmod(0o755)
    env = {'PATH': f"{stub.parent}:/usr/bin:/bin", 'WINDOW_ACK': '1',
           'PYTHON': 'python', 'API_CONFIG': '/p/test.json',
           'WORKER_CONFIG': '/p/test-worker.json', 'LAUNCH_PROOF': '/p/proof.json',
           'OUT': str(tmp_path / 'out'), 'SESSION': 'stub'}
    return subprocess.run([bash, str(SCRIPT)], capture_output=True, text=True, env=env,
                          cwd=str(tmp_path), timeout=120)


def test_shell_keeps_the_probe_exit_code_and_stops_on_failed_worker(tmp_path):
    result = _run_shell(tmp_path)
    out = tmp_path / 'out'
    # The stub benchmark exits 7; tee returns 0, so only pipefail/PIPESTATUS keeps 7.
    assert (out / 'worker-benchmark' / 'exit.txt').read_text().strip() == '7'
    # Gate FAIL on the missing report -> stop before any HTTP tier.
    assert not (out / 'http-4').exists()
    assert result.returncode == 1
    # `die` logs to stdout, which the wrapper does not pipe through a probe.
    assert 'STOP: worker gate not PASS' in result.stdout + result.stderr


def test_shell_refuses_to_load_without_the_window_tick(tmp_path):
    bash = shutil.which('bash')
    if bash is None:
        pytest.skip('bash not installed in this sandbox')
    env = {'PATH': '/usr/bin:/bin', 'API_CONFIG': '/p/a', 'WORKER_CONFIG': '/p/b',
           'LAUNCH_PROOF': '/p/c', 'OUT': str(tmp_path / 'out')}
    result = subprocess.run([bash, str(SCRIPT)], capture_output=True, text=True, env=env,
                            cwd=str(tmp_path), timeout=60)
    assert result.returncode == 3
    assert not (tmp_path / 'out').exists()


# ------------------------------------------------------- OC-32R runtime contract (real)


def test_real_runtime_shape_passes_field_by_field():
    # OC-32R item 1: verified repeats the six expected fields and adds the loopback origin.
    decision = lb.tier_gate(_http_report(16), snapshot=_snapshot(), sessions=16, exit_code=0)
    assert decision['status'] == 'PASS', decision
    assert decision['checks']['runtime_fields_match'] is True
    assert decision['checks']['origin_contract'] is True


def test_verified_missing_a_required_field_is_rejected():
    verified = {key: value for key, value in REAL_RUNTIME['verified'].items()
                if key != 'redis_db'}
    decision = lb.tier_gate(_http_report(16, runtime={
        'controlled': True, 'simulated': False,
        'expected': EXPECTED_RUNTIME, 'verified': verified}), snapshot=_snapshot(),
        sessions=16, exit_code=0)
    assert decision['status'] == 'FAIL'
    assert 'runtime_missing:verified_redis_db' in decision['reasons']


def test_verified_value_mismatch_is_rejected():
    verified = {**REAL_RUNTIME['verified'], 'database': 'py_interview'}
    decision = lb.tier_gate(_http_report(16, runtime={
        'controlled': True, 'simulated': False,
        'expected': EXPECTED_RUNTIME, 'verified': verified}), snapshot=_snapshot(),
        sessions=16, exit_code=0)
    assert decision['status'] == 'FAIL'
    assert 'runtime_binds_other_target:verified:database' in decision['reasons']


def test_both_sides_with_the_same_wrong_database_fail():
    # OC-32R2 item 1: two report-supplied objects agreeing proves nothing.
    wrong = {**EXPECTED_RUNTIME, 'database': 'different_database'}
    decision = lb.tier_gate(_http_report(16, runtime={
        'controlled': True, 'simulated': False,
        'expected': wrong, 'verified': dict(wrong)}), snapshot=_snapshot(),
        sessions=16, exit_code=0)
    assert decision['status'] == 'FAIL'
    assert decision['checks']['runtime_fields_match'] is False
    assert decision['checks']['runtime_binding_match'] is False
    assert ('runtime_binds_other_target:expected:database,verified:database'
            in decision['reasons'])


@pytest.mark.parametrize('side', ['expected', 'verified'])
def test_each_side_is_bound_to_the_contract_on_its_own(side):
    runtime = {'controlled': True, 'simulated': False,
               'expected': dict(EXPECTED_RUNTIME),
               'verified': dict(REAL_RUNTIME['verified'])}
    runtime[side] = {**runtime[side], 'redis_db': 0}
    decision = lb.tier_gate(_http_report(16, runtime=runtime), snapshot=_snapshot(),
                            sessions=16, exit_code=0)
    assert decision['status'] == 'FAIL'
    assert f'runtime_binds_other_target:{side}:redis_db' in decision['reasons']


def test_both_runtime_objects_missing_is_rejected():
    decision = lb.tier_gate(_http_report(16, runtime={'controlled': True, 'simulated': False}),
                            snapshot=_snapshot(), sessions=16, exit_code=0)
    assert decision['status'] == 'FAIL'
    assert 'runtime_missing:expected_or_verified' in decision['reasons']


def test_verified_origin_outside_the_contract_is_rejected():
    verified = {**REAL_RUNTIME['verified'], 'origin': 'http://10.0.0.7:3100'}
    decision = lb.tier_gate(_http_report(16, runtime={
        'controlled': True, 'simulated': False,
        'expected': EXPECTED_RUNTIME, 'verified': verified}), snapshot=_snapshot(),
        sessions=16, exit_code=0)
    assert decision['status'] == 'FAIL'
    assert 'verified_origin_not_loopback' in decision['reasons']


# --------------------------------------------------- OC-32R missing report / exit code


@pytest.mark.parametrize('gate', [
    lambda: lb.worker_gate(None, snapshot=_snapshot()),
    lambda: lb.tier_gate(None, snapshot=_snapshot(), sessions=4),
])
def test_missing_report_with_full_snapshot_is_not_a_pass(gate):
    decision = gate()
    assert decision['status'] != 'PASS'
    assert decision['more_samples_needed'] is True


@pytest.mark.parametrize('gate', [
    lambda: lb.worker_gate(None, snapshot=_snapshot(), exit_code=0),
    lambda: lb.tier_gate(None, snapshot=_snapshot(), sessions=4, exit_code=0),
])
def test_zero_exit_without_report_is_a_failure(gate):
    decision = gate()
    assert decision['status'] == 'FAIL'
    assert 'report_missing_after_zero_exit' in decision['reasons']


@pytest.mark.parametrize('gate', [
    lambda: lb.worker_gate(_worker_report(), snapshot=_snapshot(), exit_code=1),
    lambda: lb.tier_gate(_http_report(4), snapshot=_snapshot(), sessions=4, exit_code=1),
])
def test_nonzero_exit_fails_even_with_a_healthy_report(gate):
    decision = gate()
    assert decision['status'] == 'FAIL'
    assert decision['checks']['probe_exit_zero'] is False


def test_unknown_exit_code_keeps_the_tier_unknown():
    decision = lb.tier_gate(_http_report(4), snapshot=_snapshot(), sessions=4, exit_code=None)
    assert decision['status'] == 'UNKNOWN'


# ----------------------------------------------- OC-32R queue evidence vs history


def test_worker_history_length_is_not_pending_work():
    # Real per-wave values: pending 0 while the stream still holds 4 history entries.
    decision = lb.worker_gate(_worker_report(), snapshot=_snapshot(), exit_code=0)
    assert decision['status'] == 'PASS'
    assert decision['queue']['status'] == 'drained'
    assert decision['queue']['evidence'] == 'isolated_stream_pending'
    assert {wave['stream_length_after'] for wave in decision['queue']['waves']} == {4}


def test_worker_pending_messages_are_not_drained_and_fail_gate():
    report = _worker_report()
    report['arms'][0]['waves'][0]['queue_pending_after'] = 2
    decision = lb.worker_gate(report, snapshot=_snapshot(), exit_code=0)
    assert decision['status'] == 'FAIL'
    assert decision['checks']['queue_drained'] is False
    assert decision['queue']['status'] == 'not_drained'
    assert decision['queue']['reason'] == 'pending_messages'
    assert 'queue_not_drained:pending_messages' in decision['reasons']


def test_worker_stalled_wave_fails_gate():
    report = _worker_report()
    report['arms'][0]['waves'][0]['stalled'] = True
    decision = lb.worker_gate(report, snapshot=_snapshot(), exit_code=0)
    assert decision['status'] == 'FAIL'
    assert decision['checks']['queue_drained'] is False
    assert decision['queue']['status'] == 'not_drained'
    assert decision['queue']['reason'] == 'wave_stalled'
    assert 'queue_not_drained:wave_stalled' in decision['reasons']


@pytest.mark.parametrize('mutator,expected_reason', [
    (lambda r: r['arms'][0]['waves'][0].__setitem__('queue_pending_after', None),
     'queue_pending_not_recorded'),
    (lambda r: r['arms'][0]['waves'][0].pop('queue_pending_after'),
     'queue_pending_not_recorded'),
    (lambda r: r['arms'][1].__setitem__('waves', []),
     'queue_waves_not_recorded'),
    (lambda r: r['arms'][0].pop('waves'),
     'queue_waves_not_recorded'),
])
def test_worker_missing_queue_sampling_fails_gate(mutator, expected_reason):
    report = _worker_report()
    mutator(report)
    decision = lb.worker_gate(report, snapshot=_snapshot(), exit_code=0)
    assert decision['status'] == 'FAIL'
    assert decision['checks']['queue_drained'] is False
    assert decision['queue']['status'] == 'unknown'
    assert decision['queue']['reason'] == expected_reason
    assert f'queue_sample_missing:{expected_reason}' in decision['reasons']


def test_http_rounds_pass_but_queue_stays_unknown():
    decision = lb.tier_gate(_http_report(8), snapshot=_snapshot(), sessions=8, exit_code=0)
    assert decision['status'] == 'PASS'
    assert decision['queue'] == {
        'evidence': 'none', 'status': 'unknown',
        'reason': 'http_report_has_business_reconciliation_only', 'waves': [],
        'business_rounds_passed': True}
    promoted = lb.next_tier_decision('http-8', report=_http_report(8), snapshot=_snapshot(),
                                     sessions=8, exit_code=0)
    assert promoted['next_tier_allowed'] is True
    assert promoted['queue_drain'] == 'unknown'
    # When a caller demands drain, an unknown sample stops instead of inventing one.
    strict = lb.next_tier_decision('http-8', report=_http_report(8), snapshot=_snapshot(),
                                   sessions=8, exit_code=0, require_queue_drain=True)
    assert strict['next_tier_allowed'] is False
    assert 'queue drain is unknown' in strict['reason']


# ------------------------------------------ OC-32R memory: brake vs launch headroom


def test_launch_headroom_is_separate_from_the_safety_brake():
    low = _snapshot(available=3000, total=7526)     # 40% available: brake ok, headroom short
    assert lb.tier_gate(_http_report(4), snapshot=low, sessions=4,
                        exit_code=0)['status'] == 'PASS'
    with_headroom = lb.tier_gate(_http_report(4), snapshot=low, sessions=4, exit_code=0,
                                 headroom_mib=3200)
    assert with_headroom['status'] == 'FAIL'
    assert with_headroom['checks']['launch_headroom'] is False
    assert with_headroom['checks']['safety_min_available'] is True
    assert lb.LIMITS['first_round_resident_upper_mb'] == 2200
    plan = lb.plan(api_config='/p/a', worker_config='/p/b', launch_proof='/p/c', out='/p/o')
    assert 'safety_brake' in plan['memory_policy']
    assert 0 < lb.LAUNCH_HEADROOM_MIB < 3918  # below the host's normal available range
    assert 'safety_brake' in plan['memory_policy']


# ---------------------------------------------------- OC-32R sampling command split


def test_pg_transactions_come_from_pg_stat_database_not_activity():
    sources = bp._limits(process_rss_mb=100)['sample_sources']
    activity = sources['pg']
    assert 'pg_stat_activity' in activity
    assert 'xact_commit' not in activity and 'xact_rollback' not in activity
    assert 'pg_stat_database' in sources['pg_transactions']
    assert 'xact_commit' in sources['pg_transactions']
    assert 'pg_stat_get_backend_rss_kb' not in json.dumps(sources)
    assert 'pool' in sources['pg_connections']


# ------------------------------------------- OC-32R wrapper: exit code, brake, no promotion


def _replay_module():
    """Load the shared fixture builder (same report shapes the probes write)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        'oc32r_replay', ROOT / 'docs/records/opencode-sandbox/oc32r-replay.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


WRAPPER_STUB = '''#!/usr/bin/env python3
"""Stand-in for `python -m <probe>` that writes the real report shape under --out."""
import json
import os
import os
import sys
from pathlib import Path

ARGS = sys.argv[3:]
MODULE = sys.argv[2]


def opt(name):
    for i, token in enumerate(ARGS):
        if token == '--' + name and i + 1 < len(ARGS):
            return ARGS[i + 1]
    return None


def emit(name, data):
    target = Path(opt('out')) / name
    target.mkdir(parents=True, exist_ok=True)
    (target / 'report.json').write_text(json.dumps(data))


if MODULE == 'interview_agent.evaluation.load_baseline':
    if ARGS[:1] == ['snapshot']:
        target = Path(opt('out'))
        target.mkdir(parents=True, exist_ok=True)
        (target / 'snapshot.json').write_text(os.environ['STUB_SNAPSHOT'])
    elif ARGS[:1] in (['proof-check'], ['plan']):
        print('{"status": "PASS"}')
    elif ARGS[:1] == ['gate']:
        # Grade exactly what the wrapper points at; the real module decides.
        os.execv(os.environ['REAL_PY'], [os.environ['REAL_PY'], '-m',
                 'interview_agent.evaluation.load_baseline'] + ARGS)
    sys.exit(0)
elif MODULE == 'interview_agent.evaluation.baseline_preflight':
    print('{"fixture_gate": "ok"}')
    sys.exit(0)
elif MODULE == 'interview_agent.evaluation.interview_worker_benchmark':
    emit('run-1', json.loads(os.environ['STUB_WORKER']))
    sys.exit(int(os.environ['STUB_WORKER_EXIT']))
elif MODULE == 'interview_agent.evaluation.interview_http_concurrency':
    report = json.loads(os.environ['STUB_HTTP'])
    report['target']['sessions'] = int(opt('sessions'))
    emit('run-' + opt('sessions'), report)
    sys.exit(int(os.environ['STUB_HTTP_EXIT']))
'''


def _run_wrapper(tmp_path, *, worker_exit=0, http_exit=0, snapshot=None,
                 worker_report=None, stub_worker=None, headroom_mib=None,
                 required_queue_drain=False):
    """Run the real wrapper with a stub probe; returns (result, out dir)."""
    tmp_path = tmp_path.resolve()
    tmp_path.mkdir(parents=True, exist_ok=True)
    stub = tmp_path / 'python'
    # The sandbox has no system python3; pin the same interpreter running the tests.
    stub.write_text(WRAPPER_STUB.replace('#!/usr/bin/env python3', f'#!{sys.executable}'),
                    encoding='utf-8')
    stub.chmod(0o755)
    (tmp_path / 'snapshot.json').write_text(
        json.dumps(snapshot or _snapshot()), encoding='utf-8')
    out = tmp_path / 'out'
    if worker_report is not None:
        # An earlier run left a green report and exit 0 for this step.  It reuses the stub's
        # run id, so this run overwrites the report and only the non-zero exit is new.
        (out / 'worker-benchmark' / 'report' / 'run-1').mkdir(parents=True)
        (out / 'worker-benchmark' / 'report' / 'run-1' / 'report.json').write_text(
            json.dumps(worker_report), encoding='utf-8')
        (out / 'worker-benchmark' / 'exit.txt').write_text('0\n')
    env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'WINDOW_ACK': '1',
           'PYTHON': str(stub.resolve()), 'PYTHONPATH': str(ROOT / 'backend/src'),
           'REAL_PY': sys.executable, 'API_CONFIG': '/p/test.json',
           'WORKER_CONFIG': '/p/test-worker.json', 'LAUNCH_PROOF': '/p/proof.json',
           'OUT': str(out), 'SESSION': 'stub',
           'STUB_SNAPSHOT': (tmp_path / 'snapshot.json').read_text(),
           'STUB_WORKER': json.dumps(_worker_report() if stub_worker is None else stub_worker),
           'STUB_HTTP': json.dumps(_replay_module().http_report(4)),
           'STUB_WORKER_EXIT': str(worker_exit), 'STUB_HTTP_EXIT': str(http_exit)}
    if headroom_mib is not None:
        env['LAUNCH_HEADROOM_MIB'] = str(headroom_mib)
    if required_queue_drain:
        env['REQUIRED_QUEUE_DRAIN'] = '1'
    result = subprocess.run(['bash', str(SCRIPT)], capture_output=True, text=True,
                            env=env, cwd=str(tmp_path), timeout=120)
    return result, out


def test_healthy_stub_run_promotes_through_http_16(tmp_path):
    result, out = _run_wrapper(tmp_path / 'green')
    for step in ('worker-benchmark', 'http-4', 'http-8', 'http-16'):
        decision = json.loads((out / step / 'decision.json').read_text())
        assert decision['status'] == 'PASS', (step, decision)
        assert decision['checks']['probe_exit_zero'] is True
        assert (out / step / 'exit.txt').read_text().strip() == '0'
    assert result.returncode == 0
    assert 'all tiers PASS up to http-16' in result.stdout
    assert json.loads((out / 'snapshot-decision.json').read_text())['status'] == 'PASS'


def test_old_green_worker_report_does_not_promote_after_a_nonzero_exit(tmp_path):
    # worker-benchmark still holds a passing report from an earlier run; this run exits 9.
    result, out = _run_wrapper(tmp_path / 'worker-red', worker_exit=9,
                               worker_report=_worker_report())
    assert (out / 'worker-benchmark' / 'exit.txt').read_text().strip() == '9'
    decision = json.loads((out / 'worker-benchmark' / 'decision.json').read_text())
    assert decision['status'] == 'FAIL'
    assert decision['checks']['probe_exit_zero'] is False
    assert not (out / 'http-4').exists()
    assert result.returncode == 1


def test_old_green_http_report_does_not_promote_after_a_nonzero_exit(tmp_path):
    # http-4 passes, then a later tier keeps its old green report while the probe exits 3.
    # First a healthy run leaves http-4 green; then replay it with exit 3 over the same
    # report directory: the stale green report must not promote.
    result, out = _run_wrapper(tmp_path / 'http-red', http_exit=0)
    assert result.returncode == 0
    step = (tmp_path.resolve() / 'http-red' / 'out' / 'http-4')
    assert json.loads((step / 'decision.json').read_text())['status'] == 'PASS'
    snapshot_path = tmp_path.resolve() / 'http-red' / 'snapshot.json'
    code = lb.main(['gate', '--kind', 'http', '--report', str(step / 'report'),
                    '--snapshot', str(snapshot_path), '--sessions', '4',
                    '--exit', '3', '--json'])
    assert code == 1


def _replay_env(tmp_path, out):
    return {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'REPLAY': '1',
            'PYTHON': sys.executable, 'PYTHONPATH': str(ROOT / 'backend/src'),
            'OUT': str(tmp_path / 'out'), 'STEP_OUT': str(out)}


def test_replay_reads_report_exit_and_snapshot_from_one_step_directory(tmp_path):
    # OC-32R2 item 2: a healthy finished run leaves report/ and exit.txt in the same step
    # dir; replay grades that dir offline and passes without a fresh window tick.
    result, out = _run_wrapper(tmp_path / 'source')
    assert result.returncode == 0
    step = out / 'http-16'
    replay_out = tmp_path / 'replay'
    env = _replay_env(tmp_path, step)
    env['REPLAY_OUT'] = str(replay_out)
    replayed = subprocess.run(['bash', str(SCRIPT)], capture_output=True, text=True,
                              env=env, cwd=str(tmp_path), timeout=60)
    decision = json.loads((replay_out / 'replay-decision.json').read_text())
    assert replayed.returncode == 0, replayed.stderr
    assert decision['status'] == 'PASS', decision
    assert decision['checks']['probe_exit_zero'] is True
    assert (out / 'snapshot' / 'snapshot.json').is_file()
    # The run's own decision file is untouched.
    assert json.loads((step / 'decision.json').read_text())['status'] == 'PASS'


def test_replay_does_not_promote_a_green_report_whose_exit_file_says_9(tmp_path):
    result, out = _run_wrapper(tmp_path / 'source-red')
    assert result.returncode == 0
    step = out / 'worker-benchmark'
    (step / 'exit.txt').write_text('9\n')
    replayed = subprocess.run(['bash', str(SCRIPT)], capture_output=True, text=True,
                              env=_replay_env(tmp_path, step), cwd=str(tmp_path), timeout=60)
    decision = json.loads((step / 'replay-decision.json').read_text())
    assert replayed.returncode == 1
    assert decision['status'] == 'FAIL'
    assert decision['checks']['probe_exit_zero'] is False
    assert 'probe_exit_nonzero:9' in decision['reasons']


def test_replay_accepts_a_healthy_report_without_a_queue_sample(tmp_path):
    # The real HTTP report carries business reconciliation only; replay must not demand a
    # drain sample it was never given (matching the live tier gate).
    result, out = _run_wrapper(tmp_path / 'source-queue')
    assert result.returncode == 0
    step = out / 'http-4'
    env = _replay_env(tmp_path, step)
    replayed = subprocess.run(['bash', str(SCRIPT)], capture_output=True, text=True,
                              env=env, cwd=str(tmp_path), timeout=60)
    assert replayed.returncode == 0, replayed.stdout + replayed.stderr
    assert json.loads((step / 'replay-decision.json').read_text())['status'] == 'PASS'
    env['REQUIRED_QUEUE_DRAIN'] = '1'
    strict = subprocess.run(['bash', str(SCRIPT)], capture_output=True, text=True,
                            env=env, cwd=str(tmp_path), timeout=60)
    assert strict.returncode == 1
    strict_decision = json.loads((step / 'replay-decision.json').read_text())
    assert strict_decision['status'] == 'FAIL'
    assert strict_decision['reasons'][0].startswith('queue_drain_required:')


def test_explicit_launch_headroom_blocks_every_tier(tmp_path):
    # 3000 MiB is above the 10% brake but below the 3200 MiB margin given for this window.
    # The worker probe writes its report, so the step directory exists; the gate refuses it.
    result, out = _run_wrapper(tmp_path / 'headroom', headroom_mib=3200,
                               snapshot=_snapshot(available=3000, total=7526))
    snapshot = json.loads((out / 'snapshot-decision.json').read_text())
    assert snapshot['checks']['safety_min_available'] is True
    assert snapshot['checks']['launch_headroom'] is False
    decision = json.loads((out / 'worker-benchmark' / 'decision.json').read_text())
    assert decision['status'] == 'FAIL'
    assert decision['checks']['launch_headroom'] is False
    assert not (out / 'http-4').exists()
    assert result.returncode == 1


def test_safety_brake_alone_is_not_overridden_by_a_report(tmp_path):
    # Available below 10% of total: the brake trips even with a healthy worker report.
    result, out = _run_wrapper(tmp_path / 'brake', snapshot=_snapshot(available=700,
                                                                    total=7526))
    decision = json.loads((out / 'worker-benchmark' / 'decision.json').read_text())
    assert decision['checks']['safety_min_available'] is False
    assert decision['status'] == 'FAIL'
    assert not (out / 'http-4').exists()


def test_shell_stops_before_http_when_worker_has_positive_pending(tmp_path):
    bad_worker = _worker_report()
    bad_worker['arms'][0]['waves'][0]['queue_pending_after'] = 2
    result, out = _run_wrapper(tmp_path / 'worker-pending', stub_worker=bad_worker)
    decision = json.loads((out / 'worker-benchmark' / 'decision.json').read_text())
    assert result.returncode == 1
    assert decision['status'] == 'FAIL'
    assert decision['checks']['queue_drained'] is False
    assert decision['queue']['status'] == 'not_drained'
    assert 'queue_not_drained:pending_messages' in decision['reasons']
    assert not (out / 'http-4').exists()


@pytest.mark.parametrize('case_name,mutator,reason_prefix', [
    ('worker-stalled', lambda r: r['arms'][0]['waves'][0].__setitem__('stalled', True),
     'queue_not_drained:wave_stalled'),
    ('worker-missing-pending',
     lambda r: r['arms'][0]['waves'][0].__setitem__('queue_pending_after', None),
     'queue_sample_missing:queue_pending_not_recorded'),
    ('worker-missing-waves', lambda r: r['arms'][1].__setitem__('waves', []),
     'queue_sample_missing:queue_waves_not_recorded'),
])
def test_shell_stops_before_http_on_worker_stall_or_missing_queue_sample(
        tmp_path, case_name, mutator, reason_prefix):
    bad_worker = _worker_report()
    mutator(bad_worker)
    result, out = _run_wrapper(tmp_path / case_name, stub_worker=bad_worker)
    decision = json.loads((out / 'worker-benchmark' / 'decision.json').read_text())
    assert result.returncode == 1
    assert decision['status'] == 'FAIL'
    assert decision['checks']['queue_drained'] is False
    assert reason_prefix in decision['reasons']
    assert not (out / 'http-4').exists()


def test_replay_blocks_worker_pending_and_missing_queue_sample(tmp_path):
    result, out = _run_wrapper(tmp_path / 'source-worker')
    assert result.returncode == 0
    step = out / 'worker-benchmark'
    report_path = step / 'report' / 'run-1' / 'report.json'

    bad_pending = _worker_report()
    bad_pending['arms'][0]['waves'][0]['queue_pending_after'] = 2
    report_path.write_text(json.dumps(bad_pending), encoding='utf-8')
    replayed = subprocess.run(['bash', str(SCRIPT)], capture_output=True, text=True,
                              env=_replay_env(tmp_path, step), cwd=str(tmp_path), timeout=60)
    decision = json.loads((step / 'replay-decision.json').read_text())
    assert replayed.returncode == 1
    assert decision['status'] == 'FAIL'
    assert decision['queue']['status'] == 'not_drained'
    assert 'queue_not_drained:pending_messages' in decision['reasons']

    missing_sample = _worker_report()
    missing_sample['arms'][0]['waves'][0]['queue_pending_after'] = None
    report_path.write_text(json.dumps(missing_sample), encoding='utf-8')
    replayed_missing = subprocess.run(
        ['bash', str(SCRIPT)], capture_output=True, text=True,
        env=_replay_env(tmp_path, step), cwd=str(tmp_path), timeout=60)
    decision_missing = json.loads((step / 'replay-decision.json').read_text())
    assert replayed_missing.returncode == 1
    assert decision_missing['status'] == 'FAIL'
    assert decision_missing['queue']['status'] == 'unknown'
    assert 'queue_sample_missing:queue_pending_not_recorded' in decision_missing['reasons']


def test_http_gate_cli_and_shell_respect_explicit_queue_drain_mode(tmp_path, capsys):
    report_path = tmp_path / 'http4.json'
    snap_path = tmp_path / 'snap.json'
    report_path.write_text(json.dumps(_http_report(4)), encoding='utf-8')
    snap_path.write_text(json.dumps(_snapshot()), encoding='utf-8')

    default_code = lb.main(['gate', '--kind', 'http', '--report', str(report_path),
                            '--snapshot', str(snap_path), '--sessions', '4',
                            '--exit', '0', '--json'])
    default_decision = json.loads(capsys.readouterr().out)
    assert default_code == 0
    assert default_decision['status'] == 'PASS'
    assert default_decision['queue']['status'] == 'unknown'

    strict_code = lb.main(['gate', '--kind', 'http', '--report', str(report_path),
                           '--snapshot', str(snap_path), '--sessions', '4',
                           '--exit', '0', '--require-queue-drain', '--json'])
    strict_decision = json.loads(capsys.readouterr().out)
    assert strict_code == 1
    assert strict_decision['status'] == 'FAIL'
    assert strict_decision['queue']['status'] == 'unknown'
    assert strict_decision['reasons'][0].startswith('queue_drain_required:')

    result, out = _run_wrapper(tmp_path / 'strict-http', required_queue_drain=True)
    assert result.returncode == 1
    assert json.loads((out / 'worker-benchmark' / 'decision.json').read_text())['status'] == 'PASS'
    http4_decision = json.loads((out / 'http-4' / 'decision.json').read_text())
    assert http4_decision['status'] == 'FAIL'
    assert http4_decision['reasons'][0].startswith('queue_drain_required:')
    assert not (out / 'http-8').exists()
