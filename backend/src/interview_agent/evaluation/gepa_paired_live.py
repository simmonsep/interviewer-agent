"""Preflight and execute a bounded, real-JD GEPA comparison with a shared ledger."""

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

import httpx
from gepa import optimize

from interview_agent.api.__main__ import selector_loop
from interview_agent.billing.config import default_policy
from interview_agent.billing.ledger import BillingUnavailable
from interview_agent.interviews.agent import interview, system_prompt_for
from interview_agent.interviews.billing import InterviewPolicy
from interview_agent.interviews.contracts import question_payload
from interview_agent.interviews.followup_prompts import INSTRUCTIONS
from interview_agent.interviews.followups import EXPERIMENTAL_ADAPTIVE_VERSION
from interview_agent.runtime.deepseek import BudgetedTransport, DeepSeekProvider

from .action_judge_live import judge_task
from .followup_prompt import ROUNDS, load, pop_wire_choices, scope_for
from .gepa_followup import COMPONENT, GepaBudgetStop
from .gepa_paired import BASELINE, PairedFollowupGEPAAdapter
from .reviews import item_hash


SEED = INSTRUCTIONS[EXPERIMENTAL_ADAPTIVE_VERSION]


def instruction_digests():
    return {name: sha256(value.encode()).hexdigest() for name, value in (('baseline', BASELINE), ('seed', SEED))}


def load_plan(plan_path, suite_dir):
    plan = json.loads(plan_path.read_bytes())
    manifest, cases, _ = load(suite_dir)
    if manifest['origin'] != 'real_employer_snapshot' or plan['manifest_sha256'] != item_hash(manifest):
        raise ValueError('gepa_paired_live_suite_changed')
    if plan['instruction_sha256'] != instruction_digests():
        raise ValueError('gepa_paired_live_instruction_changed')
    selected = plan['splits']
    if set(selected) != {'development', 'validation'} or not all(selected.values()):
        raise ValueError('gepa_paired_live_splits_required')
    by_id = {case['id']: case for case in cases}
    ids = [identity for split in selected.values() for identity in split]
    if len(ids) != len(set(ids)) or any(i not in by_id for i in ids):
        raise ValueError('gepa_paired_live_case_selection_invalid')
    scoped = [{**by_id[identity], 'split': split} for split, cases_in_split in selected.items()
              for identity in cases_in_split]
    families = {case['family'] for case in scoped}
    if len(families) != len(scoped) or plan['scope_sha256'] != {
        case['id']: item_hash(scope_for(case)) for case in scoped
    }:
        raise ValueError('gepa_paired_live_scope_changed')
    return plan, scoped


class InterviewWire(BudgetedTransport):
    """Record the first normalized real request before it leaves the SDK transport."""

    def __init__(self, inner, ledger, scope, instruction, *, show_decision_choices=None):
        super().__init__(inner, ledger, None, scope)
        self.instruction = instruction
        self.first_wire_sha256 = None
        self.show_decision_choices = show_decision_choices
        self.first_request_bytes = None

    async def handle_async_request(self, request):
        if self.first_wire_sha256 is None:
            content = await request.aread()
            self.first_request_bytes = len(content)
            body = json.loads(content)
            [system] = [message for message in body['messages'] if message['role'] == 'system']
            if self.instruction not in system['content']:
                raise BillingUnavailable('gepa_paired_live_instruction_missing')
            if self.show_decision_choices is None:
                system['content'] = system['content'].replace(self.instruction, '\n[answer-decision]', 1)
            elif (pop_wire_choices(body) is not None) != self.show_decision_choices:
                raise BillingUnavailable('followup_interface_projection_mismatch')
            self.first_wire_sha256 = item_hash(body)
        return await super().handle_async_request(request)


class LivePairedAdapter(PairedFollowupGEPAAdapter):
    def __init__(self, cases, ledger, key, reflector, *, max_metric_calls, inner_factory=None):
        super().__init__(cases, {case['id']: {} for case in cases}, judge=self.judge_live,
                         max_metric_calls=max_metric_calls)
        self.ledger, self.key, self.reflector = ledger, key, reflector
        self.inner_factory = inner_factory or (lambda: httpx.AsyncHTTPTransport(retries=0))
        self.proposal_attempts = 0
        self.proposed_candidate = None
        self.search_stop = None
        self.by_prompt = {}
        self.by_pair = {}

    async def play(self, case, oracle, instruction, *, show_decision_choices=None):
        identity = case['id'], instruction, show_decision_choices
        if identity in self.by_prompt:
            return self.by_prompt[identity]
        scope = scope_for(case)
        transport = InterviewWire(self.inner_factory(), self.ledger, scope, instruction,
                                  show_decision_choices=show_decision_choices)
        prompt = system_prompt_for(scope, prefill_scope=True, max_rounds=ROUNDS, answer_prompt_text=instruction)
        provider = DeepSeekProvider(self.key, transport, system_prompt=prompt)
        try:
            decision = await interview(scope, provider, asyncio.Event(), prefill_scope=True, max_rounds=ROUNDS,
                                       show_decision_choices=show_decision_choices is True)
        finally:
            await provider.aclose()
        output = {'action': decision.action, 'question': question_payload(scope, decision)
                  if decision.action != 'finish' else None, 'tool_trace': decision.tool_log,
                  'first_wire_sha256': transport.first_wire_sha256}
        if show_decision_choices is not None:
            output.update(choice_projection_visible=show_decision_choices,
                          first_request_bytes=transport.first_request_bytes)
        self.by_prompt[identity] = output
        return output

    async def judge_live(self, inputs, _oracle, _offline_admission):
        identity = item_hash(inputs)
        if identity not in self.by_pair:
            responses = []
            self.by_pair[identity] = responses
            transport = BudgetedTransport(self.inner_factory(), self.ledger, None,
                                          {'purpose': 'gepa-paired-judge', 'input_sha256': identity})
            async with httpx.AsyncClient(transport=transport, timeout=self.ledger.policy.timeout_seconds) as client:
                for task in inputs['tasks']:
                    responses.append(await judge_task(client, inputs, task, self.ledger.policy, self.key))
        return self.by_pair[identity]

    def propose_new_texts(self, candidate, reflective_dataset, components_to_update):
        if self.proposal_attempts:
            return candidate.copy()
        self.proposal_attempts += 1
        records = reflective_dataset.get(COMPONENT, [])
        if not records:
            self.search_stop = 'no_directional_feedback'
            return candidate.copy()
        proposed = self.reflector(candidate, reflective_dataset, components_to_update)
        self.proposed_candidate = proposed
        if proposed.get(COMPONENT) == candidate[COMPONENT]:
            self.search_stop = 'reflection_returned_seed'
        return proposed


def optimize_once(engine, splits, max_metric_calls, run_dir):
    return optimize(seed_candidate={COMPONENT: SEED}, trainset=splits['development'],
                    valset=splits['validation'], adapter=engine, max_metric_calls=max_metric_calls,
                    reflection_minibatch_size=len(splits['development']),
                    stop_callbacks=lambda _state: engine.proposal_attempts >= 1,
                    seed=0, run_dir=str(run_dir), display_progress_bar=False, raise_on_exception=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--suite', type=Path, required=True)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--max-http', type=int, required=True)
    parser.add_argument('--max-nano', type=int, required=True)
    parser.add_argument('--max-metric-calls', type=int, default=10)
    parser.add_argument('--execute-live', action='store_true')
    args = parser.parse_args(argv)
    plan, cases = load_plan(args.plan, args.suite)
    policy = InterviewPolicy.model_validate(default_policy().model_dump() | {'max_payload_bytes': 65536})
    if not (args.max_http > 0 and args.max_nano >= policy.reservation_nano and args.max_metric_calls > 0):
        parser.error('invalid pilot budget')
    summary = {'plan_sha256': sha256(args.plan.read_bytes()).hexdigest(), 'splits': plan['splits'],
               'instruction_sha256': instruction_digests(), 'model': policy.model,
               'max_http': args.max_http, 'max_nano': args.max_nano, 'max_metric_calls': args.max_metric_calls,
               'reservation_nano': policy.reservation_nano, 'reflection_limit': 1}
    if not args.execute_live:
        print(json.dumps(summary, ensure_ascii=False))
        return
    if args.out is None or args.out.exists():
        parser.error('live pilot requires a new output directory')

    from interview_agent.billing.ledger import authorize
    from interview_agent.desktop import key_vault
    from .gepa_live import APP, OWNER, EvaluationLedger, reflection

    key = key_vault.load()
    if not key:
        raise SystemExit('model_credentials_unavailable')
    authorization = f'gepa-paired-{uuid4().hex}'
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / 'plan.json').write_text(json.dumps({**summary, 'authorization': authorization}), encoding='utf-8')
    ledger = EvaluationLedger(policy, authorization, APP.conninfo(), args.max_http)
    result, stop, fees = None, None, None
    authorized = False
    engine = LivePairedAdapter(cases, ledger, key, reflection(ledger, key, policy),
                               max_metric_calls=args.max_metric_calls)
    try:
        asyncio.run(authorize(OWNER, policy, authorization, args.max_nano), loop_factory=selector_loop)
        authorized = True
        result = optimize_once(engine, plan['splits'], args.max_metric_calls, args.out / 'gepa-run')
    except (BillingUnavailable, GepaBudgetStop) as error:
        stop = str(error)
    except Exception as error:
        stop = getattr(error, 'code', type(error).__name__)
        raise
    finally:
        if authorized:
            fees = asyncio.run(ledger.summary(), loop_factory=selector_loop)
        report = {'summary': {**summary, 'stop': stop or engine.search_stop,
                              'proposal_attempts': engine.proposal_attempts, 'authorized': authorized,
                              'val_scores': result.val_aggregate_scores if result else [],
                              'best_index': result.best_idx if result else None},
                  'candidates': result.candidates if result else [], 'proposed_candidate': engine.proposed_candidate,
                  'rows': engine.rows,
                  'partial_judge': engine.by_pair, 'ledger': fees}
        (args.out / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str),
                                              encoding='utf-8')
    if stop:
        raise SystemExit(2)


if __name__ == '__main__':
    main()
