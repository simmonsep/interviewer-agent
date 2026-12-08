import asyncio
import json

import httpx
import pytest

from interview_agent.api.__main__ import selector_loop
from interview_agent.evaluation.action_judge_live import judge_task
from interview_agent.evaluation.action_judge_pairs import assess, prepare
from interview_agent.evaluation.followup_prompt import LocalLedger
from interview_agent.runtime.deepseek import BudgetedTransport


def fixture():
    cases = [{'id': 'resume', 'job': 'backend', 'criterion': 'priority',
              'context': {'previous_question': '如何恢复？', 'answer': '恢复时可能重复写入。'},
              'options': ['重放前怎样核实上一次写入？', '如何给不同会话分配线程？'],
              'expected': 0, 'reference_reason': '先排查重复写入'}]
    jobs = {'backend': {'source_url': 'https://example.com/job/1', 'jd': '编排与持久化'}}
    return cases, jobs


def reply(identity, preference):
    return {'id': identity, 'preference': preference, 'reason': '对照原答判断'}


def test_reversed_orders_use_stable_option_identity_and_keep_reference_private():
    cases, jobs = fixture()
    inputs, reference = prepare(cases, jobs)
    assert 'expected' not in repr(inputs) and '先排查重复写入' not in repr(inputs)
    [first, second] = inputs['tasks']
    assert first['context'] == second['context']
    assert first['options']['A'] == second['options']['B']
    variants = [('A', 'B', 'pass'), ('A', 'A', 'order_sensitive'),
                ('B', 'A', 'fail'), ('tie', 'tie', 'tie'), ('unknown', 'A', 'unknown')]
    for a, b, expected in variants:
        output = [reply(first['id'], a), reply(second['id'], b)]
        assert assess(inputs, output, reference)['pairs']['P01']['status'] == expected
    partial = [reply(first['id'], 'A')]
    with pytest.raises(ValueError, match='action_pair_response_incomplete'):
        assess(inputs, partial, reference)
    assert assess(inputs, partial, reference, allow_partial=True)['counts']['priority']['pending'] == 1


def test_prepare_checks_group_and_assess_checks_digest():
    cases, jobs = fixture()
    with pytest.raises(ValueError, match='action_pair_job_overlap'):
        prepare(cases, jobs, excluded_groups=['https://example.com/job/1'])
    inputs, ref = prepare(cases, jobs)
    with pytest.raises(ValueError, match='action_pair_reference_changed'):
        assess({**inputs, 'extra': True}, [], ref)


def test_paired_request_uses_existing_budgeted_transport_and_validate():
    async def exercise():
        inputs, _ = prepare(*fixture())
        task = inputs['tasks'][0]
        ledger = LocalLedger()

        def respond(request):
            body = json.loads(request.content)
            assert body['response_format'] == {'type': 'json_object'}
            assert json.loads(body['messages'][1]['content']) == task
            assert 'expected' not in json.dumps(body)
            return httpx.Response(200, json={
                'choices': [{'message': {'content': json.dumps(reply(task['id'], 'A'))}}],
                'usage': {'prompt_tokens': 9, 'completion_tokens': 2},
            })

        transport = BudgetedTransport(httpx.MockTransport(respond), ledger, None, {})
        async with httpx.AsyncClient(transport=transport) as client:
            assert await judge_task(client, inputs, task, ledger.policy, 'mock') == reply(task['id'], 'A')
        assert ledger.settled == 1

    asyncio.run(exercise(), loop_factory=selector_loop)
