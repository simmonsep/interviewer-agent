"""Compare prompts or decision choices on frozen answer prefixes with a paired Judge."""

import argparse
import asyncio
import json
from pathlib import Path
import random
from uuid import uuid4

from interview_agent.api.__main__ import selector_loop
from interview_agent.billing.config import default_policy
from interview_agent.interviews.billing import InterviewPolicy

from .followup_prompt import scope_for
from .followup_quality import question_key
from .gepa_paired_live import BASELINE, SEED, LivePairedAdapter, instruction_digests
from .real_jd import archived_json
from .reviews import item_hash


def load_holdout(path):
    plan = json.loads(path.read_bytes())
    if plan['instruction_sha256'] != instruction_digests():
        raise ValueError('holdout_instruction_changed')
    cases = plan['cases']
    families = {case['family'] for case in cases}
    if len({case['id'] for case in cases}) != len(cases) or families.intersection(plan['excluded_families']):
        raise ValueError('holdout_case_overlap')
    frozen_jobs = {}
    family_by_job = {}
    answer_variants = set()
    for case in cases:
        source = archived_json(path.parent, case['archive'])
        if (str(source['id']) != case['job_id'] or not source['content']
                or case['job_id'] in plan['excluded_job_ids']):
            raise ValueError('holdout_source_invalid')
        family = case['family']
        job = (case['job_id'], case['archive']['sha256'], case['jd'])
        variant = (family, case['question'], case['probe'], case.get('cap', 12), case['answer'].strip())
        if (frozen_jobs.setdefault(family, job) != job
                or family_by_job.setdefault(case['job_id'], family) != family
                or variant in answer_variants):
            raise ValueError('holdout_case_overlap')
        answer_variants.add(variant)
    if {case['id']: item_hash(scope_for(case)) for case in cases} != plan['scope_sha256']:
        raise ValueError('holdout_scope_changed')
    return plan


def answer_variant_diagnostics(cases, rows):
    """Flag repeated published question bodies across distinct answers to the same frozen prefix."""
    groups = {}
    for case in cases:
        key = (case['family'], case['jd'], case['question'], case['probe'], case.get('cap', 12))
        groups.setdefault(key, []).append(case)
    results = {row['case']: row for row in rows}
    reports = []
    for group, variants in groups.items():
        if len({case['answer'].strip() for case in variants}) < 2:
            continue
        identities = [case['id'] for case in variants]
        arms = {}
        for arm in ('baseline', 'candidate'):
            questions = {}
            for identity in identities:
                question = results.get(identity, {}).get(arm, {}).get('question')
                if question:
                    body = (question.get('adaptive_followup') or {}).get('question') or question.get('text')
                    if body_key := question_key(body):
                        questions.setdefault(body_key, []).append(identity)
            arms[arm] = {'published': sum(map(len, questions.values())), 'distinct_bodies': len(questions),
                         'repeated_across_answers': [ids for ids in questions.values() if len(ids) > 1]}
        reports.append({'family': group[0], 'cases': identities, 'arms': arms})
    return reports


async def compare_holdout(engine, cases, *, decision_interface=False):
    for index, case in enumerate(cases):
        if decision_interface:
            # Alternate request order across pairs. Judge order is handled independently.
            order = (False, True) if index % 2 == 0 else (True, False)
            results = {enabled: await engine.play(case, {}, BASELINE, show_decision_choices=enabled)
                       for enabled in order}
            baseline, candidate = results[False], results[True]
            if baseline['first_wire_sha256'] != candidate['first_wire_sha256']:
                raise ValueError('followup_interface_outside_projection_drift')
        else:
            baseline = await engine.play(case, {}, BASELINE)
            candidate = await engine.play(case, {}, SEED)
        status, detail = await engine.compare(case, {}, candidate, baseline)
        engine.rows.append({'case': case['id'], 'status': status, 'baseline': baseline,
                            'candidate': candidate, **detail})


def blind_questions(cases, rows):
    by_id = {case['id']: case for case in cases}
    blind, key = [], {}
    for index, row in enumerate(rows, 1):
        case = by_id[row['case']]
        alias = f'H{index:02}'
        arms = ['baseline', 'candidate']
        random.Random(f"holdout-v1:{case['id']}").shuffle(arms)
        options = {}
        for label, arm in zip(('A', 'B'), arms, strict=True):
            result = row[arm]
            options[label] = (result['question'] or {}).get('text') or '结束'
        blind.append({'id': alias, 'jd': case['jd'], 'previous_question': case['question'],
                      'answer': case['answer'], 'options': options})
        key[alias] = dict(zip(('A', 'B'), arms, strict=True))
    return blind, key


def write_blind(out, blind):
    lines = ['# 答后选题独立复核', '',
             '比较哪题更能承接原答、澄清关键线索并贴合岗位。可选 A、B 或平局，写一句理由。', '']
    for row in blind:
        lines += [f"## {row['id']}", '', row['jd'], '',
                  f"原问 · {row['previous_question']}", '', f"原答 · {row['answer']}", '',
                  f"A · {row['options']['A']}", '', f"B · {row['options']['B']}", '', '复核 ·', '']
    (out / 'blind-review.md').write_text('\n'.join(lines), encoding='utf-8')


def write(out, name, data):
    (out / name).write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding='utf-8')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--max-http', type=int, required=True)
    parser.add_argument('--max-nano', type=int, required=True)
    parser.add_argument('--execute-live', action='store_true')
    parser.add_argument('--decision-interface', action='store_true',
                        help='diagnose visible decision choices using V2 in both arms')
    args = parser.parse_args(argv)
    plan = load_holdout(args.plan)
    policy = InterviewPolicy.model_validate(default_policy().model_dump() | {'max_payload_bytes': 65536})
    if args.max_http < 1 or args.max_nano < policy.reservation_nano:
        parser.error('invalid holdout budget')
    digests = instruction_digests()
    preflight = {'plan_sha256': item_hash(plan), 'cases': [row['id'] for row in plan['cases']],
                 'max_http': args.max_http, 'max_nano': args.max_nano, 'model': policy.model,
                 'comparison': 'decision_choices_v2' if args.decision_interface else 'v2_vs_v3',
                 'instruction_sha256': {
                     'baseline': digests['baseline'],
                     'candidate': digests['baseline' if args.decision_interface else 'seed'],
                 }}
    if not args.execute_live:
        print(json.dumps(preflight, ensure_ascii=False))
        return
    if args.out is None or args.out.exists():
        parser.error('live holdout requires a new output directory')

    from interview_agent.billing.ledger import authorize
    from interview_agent.desktop import key_vault
    from .gepa_live import APP, OWNER, EvaluationLedger

    key = key_vault.load()
    if not key:
        raise SystemExit('model_credentials_unavailable')
    authorization = f'gepa-holdout-{uuid4().hex}'
    args.out.mkdir(parents=True, exist_ok=False)
    write(args.out, 'plan.json', {**preflight, 'authorization': authorization})
    ledger = EvaluationLedger(policy, authorization, APP.conninfo(), args.max_http)
    # This runner passes the holdout directly to the graph and never invokes the optimizer.
    engine = LivePairedAdapter([], ledger, key, None, max_metric_calls=0)
    stop, fees, authorized = None, None, False
    try:
        asyncio.run(authorize(OWNER, policy, authorization, args.max_nano), loop_factory=selector_loop)
        authorized = True
        asyncio.run(compare_holdout(engine, plan['cases'], decision_interface=args.decision_interface),
                    loop_factory=selector_loop)
    except Exception as error:
        stop = getattr(error, 'code', type(error).__name__)
        raise
    finally:
        if authorized:
            fees = asyncio.run(ledger.summary(), loop_factory=selector_loop)
        blind, key = blind_questions(plan['cases'], engine.rows)
        write(args.out, 'report.json', {'preflight': preflight, 'stop': stop, 'ledger': fees,
                                         'rows': engine.rows, 'partial_judge': engine.by_pair,
                                         'answer_variants': answer_variant_diagnostics(plan['cases'], engine.rows)})
        write(args.out, 'blind-review.json', blind)
        write(args.out, 'blind-key.json', key)
        write_blind(args.out, blind)


if __name__ == '__main__':
    main()
