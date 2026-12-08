"""Run the official GEPA optimizer against the existing answer-decision graph.

This is an evaluation-only adapter: it reuses `replay` and the real LangGraph/SDK shim, swaps only
the registered answer-decision instruction, and returns local per-case scores and traces. The
deterministic candidate proposer is used because this handoff's paid budget is ¥0; no reflection
language model is constructed and no external HTTP is allowed.
"""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path

from gepa import EvaluationBatch, optimize

from interview_agent.api.__main__ import selector_loop
from interview_agent.interviews.followup_prompts import INSTRUCTIONS, instruction_sha256
from interview_agent.interviews.followups import (ADAPTIVE_SOURCE, ADAPTIVE_VERSION,
                                                  EXPERIMENTAL_ADAPTIVE_VERSION)

from .__main__ import write
from .followup_prompt import ROUNDS, PREFIX, load, replay, scope_for

COMPONENT = 'answer_decision'
# Evaluation-only V4: the human V3 wording plus one explicit check for a concrete failure signal.
CANDIDATE = (INSTRUCTIONS[EXPERIMENTAL_ADAPTIVE_VERSION]
             + '\n当回答给出具体故障、未知或前后不一致时，先用一个可核对的检查区分该线索，'
               '再决定沿用登记题还是临场追问。')


class GepaBudgetStop(RuntimeError):
    """Raised when the adapter's shared SDK-request budget would be exceeded."""


def _fixture(instruction, oracle):
    """Synthetic protocol double: the seed V2 misses adaptive cases, the candidate follows them."""
    if instruction == INSTRUCTIONS[ADAPTIVE_VERSION] and oracle['fixture'] == 'adaptive':
        return 'registered'
    return oracle['fixture']


def _score(result, oracle, fixture):
    question = result['question'] or {}
    action = result['action']
    if oracle['fixture'] == 'finish':
        return (1.0, 'hard:finish') if action == 'finish' else (0.0, 'hard:not_finished')
    if fixture == 'adaptive':
        hard = action == 'ask_question' and question.get('source') == ADAPTIVE_SOURCE
        return (1.0, 'adaptive_followup_used') if hard else (0.0, 'missed_answer_detail')
    if fixture in ('registered', 'bad_quote'):
        hard = question.get('question_id') == PREFIX + '-probe'
        if oracle['fixture'] == 'bad_quote':
            # An invalid citation is a hard failure; a registered fallback question must not
            # turn it into a high-quality candidate.
            return (0.0, 'hard:invalid_citation') if hard else (0.0, 'hard:not_registered')
        return (0.4, 'registered_fallback') if hard else (0.0, 'hard:not_registered')
    return (0.0, 'unknown_fixture')


class FollowupGEPAAdapter:
    """Small GEPA adapter over the existing replay; deterministic proposal, no reflection LM."""

    def __init__(self, cases, oracles, *, max_sdk_requests=20, max_metric_calls=10):
        self.cases = {case['id']: case for case in cases}
        self.oracles = oracles
        self.sdk_requests = 0
        self.max_sdk_requests = max_sdk_requests
        self.max_metric_calls = max_metric_calls
        self.evaluated_cases = 0
        self.traces = []
        self.candidate_hashes = []

    async def _run(self, batch, instruction):
        outputs, scores, trajectories = [], [], []
        for case_id in batch:
            if self.evaluated_cases >= self.max_metric_calls:
                raise GepaBudgetStop('metric_budget_exhausted')
            if self.sdk_requests + 2 > self.max_sdk_requests:
                raise GepaBudgetStop('sdk_request_budget_exhausted')
            case = self.cases[case_id]
            oracle = self.oracles[case_id]
            fixture = _fixture(instruction, oracle)
            result = await replay(scope_for(case), oracle, ADAPTIVE_VERSION,
                                  instruction=instruction, fixture=fixture)
            score, reason = _score(result, oracle, fixture)
            self.sdk_requests += result['sdk_requests']
            self.evaluated_cases += 1
            output = {'case': case_id, 'fixture': fixture, 'score': score, 'reason': reason,
                      'result': result}
            outputs.append(output)
            scores.append(score)
            trajectories.append({**output, 'jd': case['jd'], 'question': case['question'],
                                 'answer': case['answer'], 'review_focus': oracle.get('review_focus', '')})
        return EvaluationBatch(outputs=outputs, scores=scores, trajectories=trajectories)

    def evaluate(self, batch, candidate, capture_traces=False):
        instruction = candidate[COMPONENT]
        digest = sha256(instruction.encode()).hexdigest()
        if not self.candidate_hashes or self.candidate_hashes[-1] != digest:
            self.candidate_hashes.append(digest)
        result = asyncio.run(self._run(batch, instruction), loop_factory=selector_loop)
        if capture_traces:
            self.traces.extend(result.trajectories or [])
        return EvaluationBatch(outputs=result.outputs, scores=result.scores,
                               trajectories=result.trajectories if capture_traces else None)

    def make_reflective_dataset(self, candidate, eval_batch, components_to_update):
        records = []
        for row in eval_batch.trajectories or []:
            records.append({
                'Inputs': {'case_id': row['case'], 'jd': row['jd'],
                           'previous_question': row['question'], 'answer': row['answer']},
                'Generated Outputs': {'action': row['result']['action'],
                                      'question': (row['result']['question'] or {}).get('text', ''),
                                      'source': (row['result']['question'] or {}).get('source', '')},
                'Feedback': f"{row['reason']}; oracle={row['fixture']}; {row['review_focus']}",
                'score': row['score'],
            })
        return {component: records for component in components_to_update}

    def propose_new_texts(self, candidate, reflective_dataset, components_to_update):
        # A deterministic first candidate: the human V3 instruction. No model call and no
        # reflection budget is consumed; GEPA still evaluates and accepts/rejects it normally.
        return {component: CANDIDATE for component in components_to_update if component == COMPONENT}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--seed', type=int, default=0)
    parser.add_argument('--max-metric-calls', type=int, default=10)
    parser.add_argument('--max-sdk-requests', type=int, default=20)
    args = parser.parse_args(argv)
    manifest, cases, oracles = load(args.suite)
    dev = [case['id'] for case in cases if case['split'] == 'development']
    val = [case['id'] for case in cases if case['split'] == 'validation']
    adapter = FollowupGEPAAdapter(cases, oracles, max_sdk_requests=args.max_sdk_requests,
                                  max_metric_calls=args.max_metric_calls)
    seed_candidate = {COMPONENT: INSTRUCTIONS[ADAPTIVE_VERSION]}
    args.out.mkdir(parents=True, exist_ok=False)
    try:
        result = optimize(seed_candidate=seed_candidate, trainset=dev, valset=val, adapter=adapter,
                          max_metric_calls=args.max_metric_calls, seed=args.seed,
                          run_dir=str(args.out / 'gepa-run'), display_progress_bar=False,
                          raise_on_exception=True)
    except GepaBudgetStop as error:
        summary = {
            'measurement': 'gepa_synthetic_protocol', 'stop': str(error),
            'suite': manifest, 'seed': args.seed, 'max_metric_calls': args.max_metric_calls,
            'max_sdk_requests': args.max_sdk_requests, 'sdk_requests': adapter.sdk_requests,
            'evaluated_cases': adapter.evaluated_cases,
            'provider_http': 0, 'external_model_http': 0, 'cost_nano': 0,
        }
        write(args.out / 'report.json', {'summary': summary, 'candidates': [], 'traces': adapter.traces})
        print(json.dumps(summary, ensure_ascii=False))
        return 2
    candidate_rows = [{'index': index, 'sha256': sha256(candidate[COMPONENT].encode()).hexdigest(),
                       'text': candidate[COMPONENT]}
                      for index, candidate in enumerate(result.candidates)]
    summary = {
        'measurement': 'gepa_synthetic_protocol',
        'fixture_origin': 'synthetic_protocol',
        'suite': manifest,
        'seed': args.seed,
        'max_metric_calls': args.max_metric_calls,
        'max_sdk_requests': args.max_sdk_requests,
        'total_metric_calls': result.total_metric_calls,
        'best_index': result.best_idx,
        'val_aggregate_scores': result.val_aggregate_scores,
        'best_candidate_sha256': candidate_rows[result.best_idx]['sha256'] if candidate_rows else None,
        'seed_instruction_sha256': instruction_sha256(ADAPTIVE_VERSION),
        'candidate_instruction_sha256': sha256(CANDIDATE.encode()).hexdigest(),
        'sdk_requests': adapter.sdk_requests,
        'evaluated_cases': adapter.evaluated_cases,
        'provider_http': 0,
        'external_model_http': 0,
        'cost_nano': 0,
        'selected_splits': ['development', 'validation'],
        'cases': {'development': dev, 'validation': val, 'holdout': [
            case['id'] for case in cases if case['split'] == 'holdout']},
    }
    write(args.out / 'report.json', {'summary': summary, 'candidates': candidate_rows,
                                     'traces': adapter.traces})
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    main()
