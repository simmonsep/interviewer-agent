import asyncio
import json
from pathlib import Path

import httpx
import pytest

pytest.importorskip('gepa')

from interview_agent.api.__main__ import selector_loop  # noqa: E402
from interview_agent.evaluation.followup_prompt import LocalLedger, PREFIX, load, scope_for  # noqa: E402
from interview_agent.evaluation.gepa_followup import COMPONENT  # noqa: E402
from interview_agent.evaluation.gepa_paired_holdout import compare_holdout  # noqa: E402
from interview_agent.evaluation.gepa_paired_live import (  # noqa: E402
    BASELINE, SEED, LivePairedAdapter, instruction_digests, load_plan, optimize_once,
)
from interview_agent.evaluation.reviews import item_hash  # noqa: E402
from interview_agent.interviews.agent import ScriptedInterviewer  # noqa: E402


@pytest.mark.parametrize('decision_interface', [False, True])
def test_live_request_pipeline_can_stop_without_reflection(tmp_path, decision_interface):
    _, cases, _ = load(Path('benchmarks/followup-prompt-v0.1'))
    cases = [case for case in cases if case['id'] in ('D01', 'V01')]
    ledger = LocalLedger()
    visible_choices = []

    async def respond(request):
        body = json.loads(request.content)
        scope = json.loads(next(msg['content'] for msg in body['messages'] if msg['role'] == 'user'))
        visible_choices.append('choices' in scope['current_topic']['followup_comparison'])
        case = next(case for case in cases if case['answer'] == scope['answer']['text'])

        async def admitted():
            return None

        scripted = ScriptedInterviewer(scope_for(case), admitted, prefill_scope=True)
        scripted.decision = scripted.decision.model_copy(update={'topic_id': PREFIX, 'question_id': PREFIX + '-probe'})
        output = await scripted.complete([], [])
        calls = [{'id': call.id, 'type': 'function', 'function': {
            'name': call.name, 'arguments': json.dumps(dict(call.arguments), ensure_ascii=False)}}
            for call in output.tool_calls]
        return httpx.Response(200, json={'id': 'judge-smoke', 'object': 'chat.completion', 'created': 1,
            'model': ledger.policy.model, 'choices': [{'index': 0, 'finish_reason': 'tool_calls',
            'message': {'role': 'assistant', 'content': '', 'tool_calls': calls}}],
            'usage': {'prompt_tokens': 4, 'completion_tokens': 4, 'total_tokens': 8}})

    def never_reflect(*_args):
        pytest.fail('all evaluations were ties')

    engine = LivePairedAdapter(cases, ledger, 'mock', never_reflect,
                               max_metric_calls=9, inner_factory=lambda: httpx.MockTransport(respond))
    if decision_interface:
        asyncio.run(compare_holdout(engine, cases, decision_interface=True), loop_factory=selector_loop)
        assert visible_choices == [False, True, True, False]
        assert engine.proposal_attempts == 0
        assert all(row['candidate']['first_request_bytes'] > row['baseline']['first_request_bytes']
                   for row in engine.rows)
    else:
        result = optimize_once(engine, {'development': ['D01'], 'validation': ['V01']}, 9, tmp_path / 'gepa')
        assert result.val_aggregate_scores == [0.5]
        assert engine.search_stop == 'no_directional_feedback'
        assert engine.proposal_attempts == 1
    assert ledger.settled == 4
    assert all(row['status'] == 'tie' for row in engine.rows)
    assert all(row['baseline']['first_wire_sha256'] == row['candidate']['first_wire_sha256']
               for row in engine.rows)


def test_live_adapter_allows_only_one_reflection():
    results = []

    def propose(*args):
        results.append(args)
        return {COMPONENT: SEED + '\n结合具体风险提出验证问题。'}

    engine = LivePairedAdapter([], LocalLedger(), 'mock', propose, max_metric_calls=6)
    candidate = {COMPONENT: SEED}
    feedback = {COMPONENT: [{'Feedback': '稳定的成对反馈'}]}
    assert engine.propose_new_texts(candidate, feedback, [COMPONENT]) != candidate
    assert engine.proposed_candidate[COMPONENT].startswith(SEED)
    assert engine.propose_new_texts(candidate, feedback, [COMPONENT]) == candidate
    assert len(results) == 1


def test_small_pilot_uses_exact_development_batch_size(monkeypatch, tmp_path):
    def inspect(**kwargs):
        assert kwargs['trainset'] == ['G01', 'G02']
        return kwargs['reflection_minibatch_size']

    monkeypatch.setattr('interview_agent.evaluation.gepa_paired_live.optimize', inspect)
    assert optimize_once(object(), {'development': ['G01', 'G02'], 'validation': ['G03']},
                         10, tmp_path) == 2


def test_live_plan_binds_exact_scopes_and_keeps_excluded_groups(tmp_path):
    import shutil

    suite = tmp_path / 'suite'
    shutil.copytree(Path('benchmarks/followup-prompt-v0.1'), suite)
    manifest, rows, _ = load(suite)
    manifest['origin'] = 'real_employer_snapshot'  # Stub for the file validation, no real JD claim.
    (suite / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    ids = {'development': ['D01'], 'validation': ['V01']}
    plan = {'manifest_sha256': item_hash(manifest), 'splits': ids, 'instruction_sha256': instruction_digests(),
            'scope_sha256': {r['id']: item_hash(scope_for(r)) for r in rows if r['id'] in ('D01', 'V01')}}
    path = tmp_path / 'plan.json'
    path.write_text(json.dumps(plan), encoding='utf-8')
    _, cases = load_plan(path, suite)
    assert [case['id'] for case in cases] == ['D01', 'V01']
    plan['scope_sha256']['D01'] = ''
    path.write_text(json.dumps(plan), encoding='utf-8')
    with pytest.raises(ValueError, match='gepa_paired_live_scope_changed'):
        load_plan(path, suite)


def test_interview_wire_exposes_normalized_first_request():
    async def exercise():
        from interview_agent.evaluation.gepa_paired_live import InterviewWire

        ledger = LocalLedger()
        body = {'model': ledger.policy.model, 'thinking': {'type': 'disabled'}, 'stream': False,
                'max_tokens': ledger.policy.max_output_tokens,
                'messages': [{'role': 'system', 'content': 'fixed' + BASELINE}]}
        transport = InterviewWire(httpx.MockTransport(lambda _: httpx.Response(
            200, json={'usage': {'input': 1}})), ledger, {}, BASELINE)
        async with httpx.AsyncClient(transport=transport) as client:
            await client.post(ledger.policy.endpoint, json=body)
        assert ledger.settled == 1
        body['messages'][0]['content'] = 'fixed\n[answer-decision]'
        assert transport.first_wire_sha256 == item_hash(body)

    asyncio.run(exercise(), loop_factory=selector_loop)
