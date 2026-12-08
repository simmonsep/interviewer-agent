"""Run GEPA against the interview graph and a double-order offline Judge."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

import httpx
from gepa import EvaluationBatch, optimize

from interview_agent.billing.ledger import BillingUnavailable
from interview_agent.interviews.agent import InterviewFailure
from interview_agent.interviews.followup_prompts import INSTRUCTIONS
from interview_agent.interviews.followups import ADAPTIVE_VERSION
from interview_agent.runtime.deepseek import BudgetedTransport

from .__main__ import write
from .action_judge_live import judge_task
from .action_judge_pairs import assess, prepare
from .followup_prompt import LocalLedger, load, replay, scope_for
from .gepa_followup import COMPONENT, FollowupGEPAAdapter, GepaBudgetStop
from .reviews import item_hash


BASELINE = INSTRUCTIONS[ADAPTIVE_VERSION]
PROPOSED = (BASELINE + '\n当原答暴露具体失败窗口时，先问能区分原因或验证修复的检查。')
INVALID_QUOTE_CONTROL = '本机协议夹具：模拟不合法的原答引文。'
SCORES = {'win': 1.0, 'tie': 0.5, 'loss': 0.0}


def hard_rejections(result):
    reasons = [result['error']] if result.get('error') else []
    for entry in result['tool_trace']:
        if entry['tool'] != 'submit_interview_action':
            continue
        if entry['status'] != 'ok':
            reasons.append(entry.get('error_code', 'submission_rejected'))
        elif entry.get('adaptive_followup') == 'fallback':
            reasons.append(entry.get('adaptive_reason') or 'adaptive_fallback_unknown')
    if not reasons:
        question = result['question'] or {}
        if result['action'] == 'ask_question' and not question.get('text'):
            reasons.append('question_missing')
    return reasons


async def local_judge(inputs, oracle, before_request):
    """The oracle drives the mock provider, outside the anonymized Judge input."""
    ledger = LocalLedger(before_request)

    def respond(request):
        body = json.loads(request.content)
        task = json.loads(body['messages'][1]['content'])
        matches = [label for label, text in task['options'].items() if oracle['question'] in text]
        choice = matches[0] if len(matches) == 1 else 'tie'
        content = {'id': task['id'], 'preference': choice, 'reason': oracle['review_focus']}
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(content)}}],
                                         'usage': {'prompt_tokens': 5, 'completion_tokens': 3}})

    transport = BudgetedTransport(httpx.MockTransport(respond), ledger, None, {})
    async with httpx.AsyncClient(transport=transport) as client:
        return [await judge_task(client, inputs, task, ledger.policy, 'offline-not-a-key')
                for task in inputs['tasks']]


class PairedFollowupGEPAAdapter(FollowupGEPAAdapter):
    def __init__(self, cases, oracles, *, judge=local_judge, **limits):
        allowed = [case for case in cases if case['split'] in ('development', 'validation')]
        super().__init__(allowed, {case['id']: oracles[case['id']] for case in allowed}, **limits)
        self.baselines = {}
        self.judge = judge
        self.judge_requests = 0
        self.rows = []

    def admit(self, *, judge=False):
        if self.sdk_requests + self.judge_requests >= self.max_sdk_requests:
            raise BillingUnavailable('sdk_request_budget_exhausted')
        if judge:
            self.judge_requests += 1
        else:
            self.sdk_requests += 1

    async def play(self, case, oracle, instruction):
        fixture = oracle['fixture']
        if ((instruction == BASELINE and fixture == 'adaptive')
                or (instruction != INVALID_QUOTE_CONTROL and fixture == 'bad_quote')):
            fixture = 'registered'
        try:
            return await replay(scope_for(case), oracle, ADAPTIVE_VERSION, instruction=instruction,
                                fixture=fixture, before_request=self.admit)
        except InterviewFailure as error:
            return {'action': None, 'question': None, 'tool_trace': [], 'error': error.code,
                    'graph_diagnostic': error.diagnostic}

    async def compare(self, case, oracle, candidate, baseline):
        detail = {'candidate_hard': hard_rejections(candidate), 'baseline_hard': hard_rejections(baseline)}
        if detail['candidate_hard'] or detail['baseline_hard']:
            return 'hard_reject', detail
        if candidate['first_wire_sha256'] != baseline['first_wire_sha256']:
            raise ValueError('gepa_pair_first_request_drift')
        if candidate['action'] == baseline['action'] == 'finish':
            return 'tie', {**detail, 'reason': '同一冻结前缀均合法结束。'}
        if candidate['action'] != 'ask_question' or baseline['action'] != 'ask_question':
            return 'not_comparable', detail
        first, second = (row['question']['text'].strip() for row in (baseline, candidate))
        if first == second:
            return 'tie', {**detail, 'reason': '两组实际题面一致。'}
        context = {'previous_question': case['question'], 'answer': case['answer'],
                   'remaining_questions': case.get('cap', 12) - 1}
        pair = {'id': case['id'], 'job': case['family'], 'criterion': case.get('judge_criterion', 'priority'),
                'context': context, 'options': [first, second], 'expected': 1,
                'reference_reason': '索引 1 对应候选，用于解盲计算相对胜负。'}
        inputs, mapping = prepare([pair], {case['family']: {'source_url': case['family'], 'jd': case['jd']}})
        responses = await self.judge(inputs, oracle, lambda: self.admit(judge=True))
        outcome = assess(inputs, responses, mapping)['pairs']['P01']
        status = {'pass': 'win', 'fail': 'loss'}.get(outcome['status'], outcome['status'])
        return status, {**detail, 'comparison': outcome}

    async def _run(self, batch, instruction):
        outputs = []
        for case_id in batch:
            if self.evaluated_cases >= self.max_metric_calls:
                raise GepaBudgetStop('metric_budget_exhausted')
            case, oracle = self.cases[case_id], self.oracles[case_id]
            if case_id not in self.baselines:
                self.baselines[case_id] = await self.play(case, oracle, BASELINE)
            baseline = self.baselines[case_id]
            candidate = baseline if instruction == BASELINE else await self.play(case, oracle, instruction)
            status, detail = await self.compare(case, oracle, candidate, baseline)
            row = {'case': case_id, 'split': case['split'], 'instruction_sha256': sha256(instruction.encode()).hexdigest(),
                   'status': status, 'score': SCORES.get(status, 0.0),
                   'baseline': baseline, 'candidate': candidate, **detail}
            outputs.append(row)
            self.rows.append(row)
            self.evaluated_cases += 1
        return EvaluationBatch(outputs=outputs, scores=[row['score'] for row in outputs], trajectories=outputs)

    def make_reflective_dataset(self, candidate, eval_batch, components_to_update):
        records = []
        for row in eval_batch.trajectories or []:
            case = self.cases[row['case']]
            if row['status'] in ('win', 'loss'):
                feedback = [item['reason'] for item in row['comparison']['orders']]
            elif row['candidate_hard']:
                feedback = row['candidate_hard']
            else:
                continue
            records.append({
                'Inputs': {'jd': case['jd'], 'previous_question': case['question'], 'answer': case['answer']},
                'Generated Outputs': {'candidate': row['candidate']['question'], 'baseline': row['baseline']['question']},
                'Feedback': ' | '.join(feedback), 'score': row['score'],
            })
        return {component: records for component in components_to_update}

    def propose_new_texts(self, candidate, reflective_dataset, components_to_update):
        # Deterministic proposer for this offline integration run.
        return {component: PROPOSED for component in components_to_update if component == COMPONENT}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--max-metric-calls', type=int, default=10)
    parser.add_argument('--max-requests', type=int, default=30)
    args = parser.parse_args(argv)
    manifest, cases, oracles = load(args.suite)
    if manifest['origin'] != 'synthetic_protocol':
        parser.error('the offline provider requires the synthetic protocol suite')
    groups = {split: [c['id'] for c in cases if c['split'] == split]
              for split in ('development', 'validation', 'holdout')}
    args.out.mkdir(parents=True, exist_ok=False)
    engine = PairedFollowupGEPAAdapter(cases, oracles, max_sdk_requests=args.max_requests,
                                       max_metric_calls=args.max_metric_calls)
    result, stop = None, None
    try:
        result = optimize(seed_candidate={COMPONENT: BASELINE}, trainset=groups['development'],
                          valset=groups['validation'], adapter=engine, max_metric_calls=args.max_metric_calls,
                          seed=0, run_dir=str(args.out / 'gepa-run'), display_progress_bar=False,
                          raise_on_exception=True)
    except (GepaBudgetStop, BillingUnavailable) as error:
        stop = str(error)
    summary = {'measurement': 'gepa_paired_synthetic_protocol', 'suite_sha256': item_hash(manifest),
               'stop': stop, 'roles': groups, 'interview_requests': engine.sdk_requests,
               'judge_requests': engine.judge_requests, 'evaluated_cases': engine.evaluated_cases,
               'val_aggregate_scores': result.val_aggregate_scores if result else [],
               'best_index': result.best_idx if result else None, 'provider_http': 0, 'cost_nano': 0}
    write(args.out / 'report.json', {'summary': summary, 'candidates': result.candidates if result else [],
                                     'rows': engine.rows})
    print(json.dumps(summary, ensure_ascii=False))
    return 2 if stop else 0


if __name__ == '__main__':
    raise SystemExit(main())
