"""OC-32R: gate the existing probes' reports without re-running load.

Formal load is run by the trusted side in an exclusive window.  This module only *reads*
what the probes already write, so a trusted runner can replay the gate on a finished
report offline:

* :func:`plan` builds the exact command list and the closed windows for each tier;
* :func:`parse_worker_report` / :func:`parse_http_report` read only the recorded JSON;
* :func:`worker_gate` / :func:`tier_gate` decide ``PASS`` / ``FAIL`` / ``UNKNOWN``;
* :func:`next_tier_decision` answers "may the next tier start?";
* :func:`replay_step` (`replay` subcommand) gates one finished step directory: report,
  ``exit.txt`` and ``../snapshot/snapshot.json`` from the same place, decision to ``--out``.

Promotion needs three signals together: the probe's own exit code, a business report
that passes, and the resource snapshot being within limits.  A missing report, a non-zero
exit or a missing snapshot is never a pass.  Queue drain is reported separately from
business completion, and only claimed when the report carries actual queue evidence.

    PYTHONPATH=backend/src python -m interview_agent.evaluation.load_baseline plan \\
        --api-config /path/test.json --worker-config /path/test-worker.json \\
        --launch-proof /path/launch-proof.json --out .private/oc32-load

    PYTHONPATH=backend/src python -m interview_agent.evaluation.load_baseline gate \\
        --kind http --report .private/oc32-load/http-16 --sessions 16 \\
        --snapshot .private/oc32-load/snapshot/snapshot.json --exit 0

Nothing here starts a service, writes a business row or reads a credential.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = 'interview-load-baseline-v1'
DECISION_SCHEMA = 'interview-load-tier-decision-v1'

# Trusted ECS numbers recorded in the OC-32 work order; recomputed by the plan when a
# snapshot is supplied, fixed here so the plan is readable before the window.
HOST = {'cpus': 4, 'memory_total_mib': 7526, 'available_mib': 3994, 'swap': 'none'}
LIMITS = {
    'api_rss_mb': 600,
    'worker_rss_mb': 400,
    'harness_rss_mb': 1200,
    'first_round_resident_upper_mb': 2200,
    'worker_arms': (1, 2),
    'worker_sessions': 4,
    'worker_max_questions': 2,
    'http_tiers': (4, 8, 16),
    'http_rounds': 1,
    'http_max_questions': 1,
}

# Two different numbers, deliberately not merged:
#   * the safety brake is the user-agreed 10% of total memory and "no swap growth"; it is
#     always evaluated and stops a run;
#   * the launch headroom is an explicit pre-load margin the runner passes for the window.
#     4,096 MiB was *above* the host's normal available range (about 3,918-3,994 MiB), so it
#     is not the default and never describes the measured resource.
SAFETY_MIN_AVAILABLE_FRACTION = 0.10
LAUNCH_HEADROOM_MIB = 3072
WINDOW_MINUTES = {'expected': '10-16', 'reserved': 20}
STOP_CONDITIONS = [
    'queue has no progress for 5 s, or the probe reports pending (unacknowledged) messages',
    'reconciliation fails: run/session/event counts disagree, non-SUCCEEDED status, '
    'duplicate pair is not exactly one 202 and one 409 with one business result',
    'environment error: PG/Redis/API/Worker error, non-loopback target, port taken, '
    'fixture_gate rejected, launch-proof binding mismatch, probe exit non-zero',
    'original 3100 product API or EventFlow degrades during the window',
    'available memory below 10% of total, or swap grows from its start value',
    'any RSS above api/worker/harness limit at the reported role',
]

# Tools that are deliberately *not* readiness gates for the load run.
NOT_GATES = ['vite', 'chromium', 'node', 'playwright']

REQUIRED_RUNTIME_FIELDS = ('mode', 'database', 'redis_db', 'assessment_mode',
                           'provider', 'transport')


# --------------------------------------------------------------------------- planning


def _shell_quote(value):
    text = str(value)
    if all(ch.isalnum() or ch in '-_./:=@' for ch in text):
        return text
    return "'" + text.replace("'", "'\"'\"'") + "'"


def _python(module, *args):
    return ('env', 'PYTHONPATH=backend/src', 'python', '-m', module, *args)


def plan(*, api_config, worker_config, owner_config=None, launch_proof=None, out):
    """Return the ordered command plan; paths are the caller's, no file is read."""
    out = str(out)
    owner = str(owner_config) if owner_config else None
    worker_cmd = _python(
        'interview_agent.evaluation.interview_worker_benchmark',
        '--api-config', api_config, '--worker-config', worker_config,
        *(('--owner-config', owner) if owner else ()),
        '--sessions', str(LIMITS['worker_sessions']),
        '--max-questions', str(LIMITS['worker_max_questions']),
        '--workers', *[str(item) for item in LIMITS['worker_arms']],
        '--out', f'{out}/worker-benchmark')
    tiers = []
    for sessions in LIMITS['http_tiers']:
        tier_out = f'{out}/http-{sessions}'
        tiers.append({
            'tier': sessions,
            'out': tier_out,
            'command': _python(
                'interview_agent.evaluation.interview_http_concurrency', 'run',
                '--api-config', api_config, '--worker-config', worker_config,
                *(('--owner-config', owner) if owner else ()),
                '--sessions', str(sessions),
                '--rounds', str(LIMITS['http_rounds']),
                '--max-questions', str(LIMITS['http_max_questions']),
                '--out', tier_out),
            # The report lands under <out>/<run_id>/, so the gate is given the parent.
            'report_dir': tier_out,
            'sample_log': f'{tier_out}/sample.log',
            'exit_file': f'{tier_out}/exit.txt',
        })
    preflight = _python(
        'interview_agent.evaluation.baseline_preflight',
        '--api-config', api_config, '--worker-config', worker_config,
        *((('--launch-proof', launch_proof),) if launch_proof else ()),
        '--out', f'{out}/preflight')
    proof_check = _python(
        'interview_agent.evaluation.load_baseline', 'proof-check',
        '--launch-proof', launch_proof or '<launch-proof.json>',
        '--api-config', api_config, '--worker-config', worker_config)
    snapshot = _python(
        'interview_agent.evaluation.load_baseline', 'snapshot', '--out', f'{out}/snapshot')
    return {
        'schema': SCHEMA,
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'host': HOST,
        'limits': LIMITS,
        'memory_policy': {
            'safety_brake': f'available < {SAFETY_MIN_AVAILABLE_FRACTION:.0%} of total, '
                            'or swap grows from its start value',
            'launch_headroom_mib': LAUNCH_HEADROOM_MIB,
            'launch_headroom_source': 'explicit --headroom-mib / HOST_ALLOW_MIB for the '
                                      'window; not a measured value',
        },
        'window_minutes': WINDOW_MINUTES,
        'stop_conditions': STOP_CONDITIONS,
        'not_readiness_gates': NOT_GATES,
        'paths': {'out': out, 'launch_proof': launch_proof, 'owner_config': owner},
        'steps': [
            {'id': 'proof', 'command': proof_check,
             'why': 'launch-proof must name this test pair; a mismatch stops before load'},
            {'id': 'preflight', 'command': preflight,
             'why': 'read-only: fixture gate, ports, memory, tools'},
            {'id': 'snapshot', 'command': snapshot,
             'why': 'host memory/swap baseline before any tier'},
            {'id': 'worker-benchmark', 'command': worker_cmd,
             'out': f'{out}/worker-benchmark',
             'sample_log': f'{out}/worker-benchmark/sample.log',
             'exit_file': f'{out}/worker-benchmark/exit.txt',
             'why': '4 sessions x 2 questions, 1 vs 2 Workers, sequential arms'},
            *[{'id': f'http-{tier["tier"]}', 'command': tier['command'],
               'out': tier['out'], 'sample_log': tier['sample_log'],
               'exit_file': tier['exit_file'],
               'why': (f'{tier["tier"]} synthetic sessions, 1 round x 1 question, '
                       'duplicate pair; only after every earlier tier passed')}
              for tier in tiers],
        ],
        'http_tiers': tiers,
        'pipeline_exit_contract': (
            'every step runs as `set -o pipefail; <cmd> 2>&1 | tee <log>`; the exit code '
            'written to exit.txt is the probe\'s, never tee\'s. Acceptance needs the exit '
            'code, the JSON gate and the snapshot together.'),
        'upgrade_rule': (
            'next tier starts only when the probe exit is 0, the current gate is PASS and '
            'the resource snapshot is within limits; otherwise STOP at the current tier.'),
    }


# ----------------------------------------------------------------------- report gates


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _report_dir(path, kind):
    path = Path(path)
    if path.is_file():
        return path
    if not path.is_dir():
        return path
    if (path / 'report.json').is_file():
        # A bare worker/gate fixture directory holds the report itself.
        return path / 'report.json'
    candidates = [item for item in sorted(path.glob('*/report.json'))
                  if item.parent.name != 'worker-benchmark']
    if len(candidates) != 1:
        raise ValueError(f'{kind}_report_ambiguous:{len(candidates)}')
    return candidates[0]


def parse_worker_report(path):
    """Read ``report.json`` from the benchmark (or from its run directory)."""
    path = _report_dir(path, 'worker')
    report = json.loads(path.read_text(encoding='utf-8'))
    if 'arms' not in report or 'scenario' not in report:
        raise ValueError('worker_report_schema')
    return report


def parse_http_report(path):
    """Read ``report.json`` from an HTTP tier directory (``<out>/<run_id>/report.json``)."""
    path = _report_dir(path, 'http')
    report = json.loads(path.read_text(encoding='utf-8'))
    if 'rounds' not in report or 'target' not in report:
        raise ValueError('http_report_schema')
    return report


def snapshot_gate(snapshot, *, headroom_mib=None):
    """The host safety brake on its own: may load continue at all right now?"""
    checks = _resource_checks(snapshot, headroom_mib=headroom_mib)
    if checks is None:
        return _decision('snapshot', ['snapshot_missing'], {}, None)
    return _decision('snapshot', [], checks, snapshot)


def replay_step(step, *, kind=None, require_queue_drain=False, headroom_mib=None,
                out=None):
    """Read-only gate over one *finished* step directory; no probe is re-run.

    ``<step>/report`` (or a single child run directory) supplies the business report,
    ``<step>/exit.txt`` the probe's own exit code, and ``<step>/../snapshot/snapshot.json``
    the resource snapshot.  ``kind`` is derived from ``http-<n>`` or
    ``worker-benchmark`` when not given.  The decision is written to
    ``<out>/replay-decision.json`` (``<step>/replay-decision.json`` by default).

    Queue drain is not required by default, matching the live HTTP tier gate: an HTTP
    report carries business reconciliation only, so demanding a drain sample would refuse
    a healthy tier.  Pass ``require_queue_drain=True`` to demand real evidence explicitly.
    This is a historical decision, not a licence to start load.
    """
    step = Path(step)
    name = step.name
    if kind is None:
        kind = ('worker' if name == 'worker-benchmark'
                else 'http' if name.startswith('http-') else None)
    sessions = None
    if kind == 'http':
        sessions = int(name.split('-', 1)[1])
    elif kind != 'worker':
        return _decision(f'replay:{name}', [f'replay_unsupported_step:{name}'], {}, None)
    snapshot_path = step.parent / 'snapshot' / 'snapshot.json'
    snapshot_data = None
    try:
        snapshot_data = json.loads(snapshot_path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        # A missing snapshot is UNKNOWN, never a pass.
        decision = _decision(name, [f'snapshot:{error}'], {}, None)
        return _write_replay(decision, step, out)
    exit_path = step / 'exit.txt'
    exit_code = None
    if exit_path.is_file():
        text = exit_path.read_text(encoding='utf-8').strip()
        try:
            exit_code = int(text)
        except ValueError:
            exit_code = None  # "unknown": the gate grades UNKNOWN, never PASS
    report = None
    try:
        report = (parse_worker_report(step / 'report') if kind == 'worker'
                  else parse_http_report(step / 'report'))
    except (OSError, ValueError) as error:
        return _write_replay(_decision(name, [f'report:{error}'], {}, snapshot_data),
                            step, out)
    if kind == 'worker':
        decision = worker_gate(report, snapshot=snapshot_data, exit_code=exit_code,
                               headroom_mib=headroom_mib)
    else:
        # Same rule as the live HTTP tier gate: business reconciliation, drain unknown.
        # ``--require-queue-drain`` additionally demands a sampled drain (no sample stops).
        decision = tier_gate(report, snapshot=snapshot_data, sessions=sessions,
                             exit_code=exit_code, headroom_mib=headroom_mib)
        if require_queue_drain:
            decision = _enforce_queue_drain(decision)
    return _write_replay(decision, step, out)


def _enforce_queue_drain(decision):
    queue = decision.get('queue') or {}
    if decision['status'] == 'PASS' and queue.get('status') != 'drained':
        return {**decision, 'status': 'FAIL',
                'reasons': decision['reasons']
                + [f"queue_drain_required:queue drain is {queue.get('status')}"
                   f" ({queue.get('reason')})"],
                'more_samples_needed': False}
    return decision


def _write_replay(decision, step, out):
    target = Path(out) if out else Path(step)
    target.mkdir(parents=True, exist_ok=True)
    (target / 'replay-decision.json').write_text(
        json.dumps(decision, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return decision


def _resource_checks(snapshot, *, role_rss_mb=None, headroom_mib=None):
    """Safety brake always; launch headroom only when the runner supplied one."""
    if snapshot is None:
        return None
    checks = {}
    total = _num(snapshot.get('memory_total_mib'))
    available = _num(snapshot.get('available_mib'))
    if total is None or available is None:
        checks['memory_reported'] = False
    else:
        checks['memory_reported'] = True
        checks['safety_min_available'] = (
            available / total >= SAFETY_MIN_AVAILABLE_FRACTION)
        if headroom_mib is not None:
            checks['launch_headroom'] = available >= float(headroom_mib)
    swap = snapshot.get('swap_used_mib')
    baseline_swap = snapshot.get('swap_used_mib_start')
    if swap is None or baseline_swap is None:
        checks['swap_not_growing'] = None
    else:
        checks['swap_not_growing'] = swap <= baseline_swap
    if role_rss_mb is not None:
        checks['rss_within_limits'] = (
            role_rss_mb['api'] <= LIMITS['api_rss_mb']
            and role_rss_mb['worker'] <= LIMITS['worker_rss_mb']
            and role_rss_mb['harness'] <= LIMITS['harness_rss_mb'])
    return checks


def _decision(name, reasons, checks, snapshot):
    if reasons or any(value is False for value in checks.values()):
        status = 'FAIL'
    elif any(value is None for value in checks.values()) or snapshot is None:
        status = 'UNKNOWN'
    else:
        status = 'PASS'
    return {'schema': DECISION_SCHEMA, 'tier': name, 'status': status,
            'checks': checks, 'reasons': reasons,
            'more_samples_needed': status != 'PASS' or any(v is None for v in checks.values())}


def _contract_runtime():
    """The six fields and values the probe contract allows (the trusted test pair)."""
    from interview_agent.evaluation.interview_http_concurrency import expected_runtime

    return expected_runtime()


def _runtime_checks(runtime):
    """``expected`` and ``verified`` are each checked against the code contract.

    Both objects come from the report, so agreeing with each other proves nothing: a report
    that sets both ``database`` values to the same wrong name would pass a comparison.
    Every required field must equal ``interview_http_concurrency.expected_runtime()``, in
    both objects.  ``verified`` may also carry the loopback ``origin`` the probe bound,
    which follows the existing target contract (http, loopback host, no credentials).

    The results are shown as a pair of booleans (``runtime_fields_match``,
    ``runtime_binding_match``) so an existing consumer keeps reading one check.
    """
    reasons = []
    checks = {}
    contract = _contract_runtime()
    expected = runtime.get('expected')
    verified = runtime.get('verified')
    if not isinstance(expected, dict) or not isinstance(verified, dict):
        checks['runtime_fields_present'] = False
        return checks, ['runtime_missing:expected_or_verified']
    missing = [f'{side}_{name}' for side, item in (('expected', expected),
                                                   ('verified', verified))
               for name in REQUIRED_RUNTIME_FIELDS if name not in item]
    checks['runtime_fields_present'] = not missing
    if missing:
        reasons.append('runtime_missing:' + ','.join(missing))
    differ = [f'{side}:{name}' for side, item in (('expected', expected),
                                                 ('verified', verified))
              for name in REQUIRED_RUNTIME_FIELDS
              if name in item and item.get(name) != contract[name]]
    checks['runtime_fields_match'] = checks['runtime_binding_match'] = not differ
    if differ:
        reasons.append('runtime_binds_other_target:' + ','.join(differ))
    origin = verified.get('origin')
    if origin is None:
        # Not in this probe's contract, so it is optional; when present it must be the
        # loopback target this probe binds.
        checks['origin_contract'] = True
    else:
        checks['origin_contract'] = _origin_ok(origin)
        if not checks['origin_contract']:
            reasons.append('verified_origin_not_loopback')
    return checks, reasons


def _origin_ok(origin):
    from urllib.parse import urlsplit

    parsed = urlsplit(str(origin))
    return (parsed.scheme == 'http' and not parsed.username and not parsed.password
            and (parsed.hostname or '').lower() in {'127.0.0.1', 'localhost', '::1'})


def _queue_drain(report):
    """Queue evidence and business completion, reported separately.

    * Worker waves record a real ``queue_pending_after`` from the isolated stream, so that
      is queue evidence.  ``stream_length_after`` is history (a drained stream keeps its
      entries) and is never read as pending work.
    * HTTP rounds record business reconciliation only; they carry no queue sample, so drain
      stays ``unknown`` instead of being claimed from ``rounds[].passed``.
    """
    arms = report.get('arms') or []
    waves = []
    missing_arm_waves = []
    for arm in arms:
        arm_waves = arm.get('waves') or []
        if not arm_waves:
            missing_arm_waves.append(arm.get('workers'))
        for wave in arm_waves:
            waves.append({'arm': arm.get('workers'), 'wave': wave.get('name'),
                          'pending': wave.get('queue_pending_after'),
                          'stream_length_after': wave.get('stream_length_after'),
                          'stalled': wave.get('stalled')})
    rounds = report.get('rounds') or []
    if arms or waves:
        pending_values = [_num(item['pending']) for item in waves]
        if any(item.get('stalled') for item in waves):
            status = 'not_drained'
            reason = 'wave_stalled'
        elif any(value is not None and value > 0 for value in pending_values):
            status = 'not_drained'
            reason = 'pending_messages'
        elif not waves or missing_arm_waves:
            status = 'unknown'
            reason = 'queue_waves_not_recorded'
        elif any(value is None or value < 0 for value in pending_values):
            status = 'unknown'
            reason = 'queue_pending_not_recorded'
        else:
            status = 'drained'
            reason = 'queue_pending_after_zero'
        return {'evidence': 'isolated_stream_pending', 'status': status, 'reason': reason,
                'waves': waves, 'business_rounds_passed': None}
    if rounds:
        return {'evidence': 'none', 'status': 'unknown',
                'reason': 'http_report_has_business_reconciliation_only',
                'waves': [], 'business_rounds_passed': all(item.get('passed') is True
                                                           for item in rounds)}
    return {'evidence': 'none', 'status': 'unknown', 'reason': 'no_report',
            'waves': [], 'business_rounds_passed': None}


def _exit_check(exit_code):
    """Missing exit code is unknown; any non-zero is a stop."""
    if exit_code is None:
        return None
    return int(exit_code) == 0


def worker_gate(report=None, *, snapshot=None, error=None, role_rss_mb=None,
                exit_code=None, headroom_mib=None):
    """Gate for the 1-vs-2 Worker benchmark."""
    reasons = []
    checks = {}
    if error:
        reasons.append(f'runner:{error}')
    checks['probe_exit_zero'] = _exit_check(exit_code)
    if checks['probe_exit_zero'] is False:
        # The probe's own failure is why promotion stops ("probe exit non-zero").
        reasons.append(f'probe_exit_nonzero:{int(exit_code)}')
    if checks['probe_exit_zero'] is not False:
        checks['report_present'] = report is not None
        if report is None and checks['probe_exit_zero'] is True:
            reasons.append('report_missing_after_zero_exit')
    if report is not None:
        scenario = report.get('scenario') or {}
        target = (LIMITS['worker_sessions'], LIMITS['worker_max_questions'])
        checks['report_present'] = True
        checks['scenario_4x2'] = (scenario.get('sessions'), scenario.get('max_questions')) == target
        arms = {arm.get('workers'): arm for arm in report.get('arms') or []}
        checks['both_arms_present'] = set(arms) == set(LIMITS['worker_arms'])
        report_checks = report.get('checks') or {}
        checks['all_arm_checks_passed'] = report_checks.get('all_arm_checks_passed') is True
        checks['same_scenario_all_arms'] = report_checks.get('same_scenario_all_arms') is True
        for workers, arm in arms.items():
            wave_checks = (arm.get('checks') or {})
            zero = [name for name, value in wave_checks.items() if value is False]
            checks[f'arm_{workers}_checks'] = not zero
            if zero:
                reasons.append(f'arm_{workers}_failed:{",".join(sorted(zero))}')
        model = report.get('model') or {}
        checks['scripted_only'] = (model.get('provider') == 'scripted'
                                   and model.get('live_http_calls') in (0, None))
        environment = report.get('environment') or {}
        checks['test_pair'] = (environment.get('api_mode') == 'test'
                               and environment.get('worker_mode') == 'test'
                               and environment.get('database') == 'py_interview_test'
                               and environment.get('redis_db') == 1)
    queue = _queue_drain(report or {})
    if report is not None:
        checks['queue_drained'] = queue['status'] == 'drained'
        if queue['status'] == 'not_drained':
            reasons.append(f"queue_not_drained:{queue['reason']}")
        elif queue['status'] != 'drained':
            reasons.append(f"queue_sample_missing:{queue['reason']}")
    resources = _resource_checks(snapshot, role_rss_mb=role_rss_mb, headroom_mib=headroom_mib)
    if resources is not None:
        checks.update(resources)
    decision = _decision('worker-benchmark', reasons, checks, snapshot)
    decision['queue'] = queue
    return decision


def tier_gate(report=None, *, snapshot=None, error=None, sessions=None, role_rss_mb=None,
              exit_code=None, headroom_mib=None):
    """Gate for one HTTP tier; promotion needs exit 0, PASS and resources."""
    reasons = []
    checks = {}
    if error:
        reasons.append(f'runner:{error}')
    checks['probe_exit_zero'] = _exit_check(exit_code)
    if checks['probe_exit_zero'] is False:
        # The probe's own failure is why promotion stops ("probe exit non-zero").
        reasons.append(f'probe_exit_nonzero:{int(exit_code)}')
    if checks['probe_exit_zero'] is not False:
        checks['report_present'] = report is not None
        if report is None and checks['probe_exit_zero'] is True:
            reasons.append('report_missing_after_zero_exit')
    if report is not None:
        target = report.get('target') or {}
        checks['report_present'] = True
        if sessions is not None:
            checks['sessions'] = target.get('sessions') == sessions
        checks['one_round_one_question'] = (
            target.get('rounds') == LIMITS['http_rounds']
            and target.get('max_questions') == LIMITS['http_max_questions'])
        checks['loopback'] = target.get('loopback') is True
        runtime = report.get('runtime') or {}
        checks['controlled'] = runtime.get('controlled') is True
        checks['not_simulated'] = runtime.get('simulated') is False
        runtime_checks, runtime_reasons = _runtime_checks(runtime)
        checks.update(runtime_checks)
        reasons.extend(runtime_reasons)
        rounds = report.get('rounds') or []
        checks['round_passed'] = bool(rounds) and all(item.get('passed') is True for item in rounds)
        for item in rounds:
            for name in ('timeouts', 'environment_failures', 'conflicts'):
                if item.get(name):
                    reasons.append(f"round_{item.get('round')}_{name}:{item[name]}")
        duplicate = report.get('duplicate')
        checks['duplicate_exactly_once'] = duplicate is not None and duplicate.get('passed') is True
        checks['probe_passed'] = (report.get('checks') or {}).get('passed') is True
        model = report.get('model') or {}
        checks['scripted_only'] = model.get('live_http_calls') in (0, None)
    resources = _resource_checks(snapshot, role_rss_mb=role_rss_mb, headroom_mib=headroom_mib)
    if resources is not None:
        checks.update(resources)
    decision = _decision(f'http-{sessions}', reasons, checks, snapshot)
    decision['queue'] = _queue_drain(report or {})
    return decision


def next_tier_decision(current, *, report=None, snapshot=None, error=None,
                       sessions=None, role_rss_mb=None, exit_code=None, headroom_mib=None,
                       require_queue_drain=False):
    """Whether the next tier may start, from the current tier's evidence only.

    ``require_queue_drain`` defaults to off: the HTTP reports do not sample the queue, so
    demanding a drain there would either fail every healthy tier or invent a number.
    When a caller turns it on, only real queue evidence counts and ``unknown`` stops.
    """
    gate = tier_gate(report, snapshot=snapshot, error=error, sessions=sessions,
                     role_rss_mb=role_rss_mb, exit_code=exit_code,
                     headroom_mib=headroom_mib)
    queue = gate['queue']
    if gate['status'] != 'PASS':
        allowed = False
        reason = f"stop_here: gate is {gate['status']}"
    elif require_queue_drain and queue['status'] != 'drained':
        allowed = False
        reason = f"stop_here: queue drain is {queue['status']} ({queue['reason']})"
    else:
        allowed = True
        reason = ('pass_with_queue_evidence' if queue['status'] == 'drained'
                  else f'pass_without_queue_evidence ({queue["reason"]})')
    return {'schema': DECISION_SCHEMA, 'current': current, 'gate': gate,
            'queue_drain': queue['status'], 'queue_evidence': queue['evidence'],
            'next_tier_allowed': allowed, 'reason': reason}


# --------------------------------------------------------------- launch-proof binding


def proof_check(proof, *, api_config, worker_config):
    """The recorded proof must still verify for this pair now.

    The proof only stores config *paths* and a runtime fingerprint, so the binding is
    re-checked the same way the HTTP probe does it: reload the configs, compare paths
    and the verified runtime.  A file edited after the proof fails here.
    """
    from interview_agent.evaluation.interview_http_concurrency import ProbeError

    reasons = []
    proof = dict(proof or {})
    pair_ok = (str(proof.get('api_config_path')) == str(Path(api_config)))
    worker_ok = str(proof.get('worker_config_path')) == str(Path(worker_config))
    if not pair_ok:
        reasons.append('api_config_path:mismatch')
    if not worker_ok:
        reasons.append('worker_config_path:mismatch')
    verified = None
    if proof.get('base_url'):
        try:
            verified = verify_launch_proof_from_dict(proof)
        except ProbeError as error:
            reasons.append(f"launch_proof:{error.code}")
    else:
        reasons.append('base_url:missing')
    return {'schema': DECISION_SCHEMA, 'tier': 'launch-proof',
            'status': 'FAIL' if reasons else 'PASS',
            'checks': {'api_config_bound': pair_ok, 'worker_config_bound': worker_ok,
                       'runtime_matches': verified is not None},
            'reasons': reasons, 'more_samples_needed': bool(reasons), 'verified': verified}


def verify_launch_proof_from_dict(proof):
    """Re-run the probe's proof check on an already-parsed record (no credentials echoed)."""
    import tempfile

    from interview_agent.evaluation.interview_http_concurrency import verify_launch_proof

    with tempfile.TemporaryDirectory(prefix='oc32-proof-') as folder:
        path = Path(folder) / 'launch-proof.json'
        path.write_text(json.dumps(proof, ensure_ascii=False), encoding='utf-8')
        result = verify_launch_proof(path, proof.get('base_url'))
    return {'run_id': result['run_id'], 'created_at': result.get('created_at')}


def snapshot(*, out=None):
    """Host memory/swap/CPU; read-only.  Never samples PG or Redis."""
    try:
        fields = {}
        for line in Path('/proc/meminfo').read_text(encoding='utf-8').splitlines():
            key, _, rest = line.partition(':')
            fields[key] = int(rest.split()[0]) // 1024
    except (OSError, ValueError, IndexError):
        fields = {}
    try:
        cpus = len(__import__('os').sched_getaffinity(0))
    except (AttributeError, OSError):
        cpus = __import__('os').cpu_count()
    total = fields.get('MemTotal')
    available = fields.get('MemAvailable')
    swap_total = fields.get('SwapTotal')
    swap_free = fields.get('SwapFree')
    swap_used = (swap_total - swap_free
                 if swap_total is not None and swap_free is not None else None)
    data = {
        'schema': 'interview-host-snapshot-v1',
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'cpus': cpus,
        'memory_total_mib': total,
        'available_mib': available,
        'available_fraction': (round(available / total, 3)
                               if total and available is not None else None),
        'swap_used_mib': swap_used,
        'swap_used_mib_start': swap_used,
    }
    if out:
        target = Path(out)
        target.mkdir(parents=True, exist_ok=True)
        (target / 'snapshot.json').write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return data


# ----------------------------------------------------------------------------- CLI


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)

    planner = sub.add_parser('plan')
    planner.add_argument('--api-config', required=True)
    planner.add_argument('--worker-config', required=True)
    planner.add_argument('--owner-config')
    planner.add_argument('--launch-proof')
    planner.add_argument('--out', required=True)

    prover = sub.add_parser('proof-check')
    prover.add_argument('--launch-proof', required=True)
    prover.add_argument('--api-config', required=True)
    prover.add_argument('--worker-config', required=True)

    gate = sub.add_parser('gate')
    gate.add_argument('--kind', choices=['worker', 'http', 'snapshot'],
                      required=True)
    gate.add_argument('--report')
    gate.add_argument('--snapshot')
    gate.add_argument('--sessions', type=int)
    gate.add_argument('--exit', dest='exit_code', type=int,
                      help='the probe\'s own exit code; non-zero always stops')
    gate.add_argument('--headroom-mib', type=float)
    gate.add_argument('--require-queue-drain', action='store_true')
    gate.add_argument('--error')
    gate.add_argument('--json', action='store_true',
                      help='print only the decision JSON')

    snap = sub.add_parser('snapshot')
    snap.add_argument('--out')

    replayer = sub.add_parser('replay')
    replayer.add_argument('--step', required=True,
                          help='one finished step dir: <run report> and exit.txt')
    replayer.add_argument('--kind', choices=['worker', 'http'],
                          help='derived from the step directory name when omitted')
    replayer.add_argument('--out', help='where to write replay-decision.json')
    replayer.add_argument('--require-queue-drain', action='store_true')
    replayer.add_argument('--headroom-mib', type=float)

    args = parser.parse_args(argv)
    if args.command == 'plan' and not args.launch_proof:
        parser.error('plan requires --launch-proof (the recorded binding is what gets run)')
    if args.command == 'plan':
        data = plan(api_config=args.api_config, worker_config=args.worker_config,
                    owner_config=args.owner_config, launch_proof=args.launch_proof,
                    out=args.out)
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    if args.command == 'proof-check':
        proof = json.loads(Path(args.launch_proof).read_text(encoding='utf-8'))
        result = proof_check(proof, api_config=args.api_config,
                             worker_config=args.worker_config)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result['status'] == 'PASS' else 1
    if args.command == 'snapshot':
        print(json.dumps(snapshot(out=args.out), ensure_ascii=False, indent=2))
        return 0
    if args.command == 'replay':
        # One finished step directory supplies the report, its exit code and the snapshot
        # beside it; nothing is re-run and no service is contacted.
        return _emit(replay_step(
            args.step, kind=args.kind,
            require_queue_drain=args.require_queue_drain,
            headroom_mib=args.headroom_mib, out=args.out))
    snapshot_data = None
    if args.snapshot:
        try:
            snapshot_data = json.loads(Path(args.snapshot).read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            # An unreadable snapshot is UNKNOWN, never a pass.
            return _emit(_decision(args.kind, [f'snapshot:{error}'], {}, None))
    if args.kind == 'snapshot':
        # Safety brake only; it never reads a probe report or an exit code.
        return _emit(snapshot_gate(snapshot_data, headroom_mib=args.headroom_mib))
    report = None
    if args.report:
        try:
            report = (parse_worker_report(args.report) if args.kind == 'worker'
                      else parse_http_report(args.report))
        except (OSError, ValueError) as error:
            return _emit(_decision(args.kind, [f'report:{error}'], {}, snapshot_data))
    if args.kind == 'worker':
        decision = worker_gate(report, snapshot=snapshot_data, error=args.error,
                               exit_code=args.exit_code, headroom_mib=args.headroom_mib)
    else:
        decision = tier_gate(report, snapshot=snapshot_data, error=args.error,
                             sessions=args.sessions, exit_code=args.exit_code,
                             headroom_mib=args.headroom_mib)
        if args.require_queue_drain:
            decision = _enforce_queue_drain(decision)
    return _emit(decision)


def _emit(decision):
    print(json.dumps(decision, ensure_ascii=False))
    # PASS is 0, UNKNOWN is 2 (more samples), FAIL is 1: a caller cannot promote on 2.
    return {'PASS': 0, 'UNKNOWN': 2, 'FAIL': 1}[decision['status']]


if __name__ == '__main__':
    sys.exit(main())
