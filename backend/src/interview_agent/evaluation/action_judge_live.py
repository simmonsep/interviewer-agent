"""Run one frozen Judge pilot through the existing DeepSeek evaluation ledger."""

import argparse
import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx

from interview_agent.billing.config import default_policy
from interview_agent.runtime.deepseek import BudgetedTransport

from .action_judge import score_index
from .action_judge_pairs import validate_pair_response
from .reviews import item_hash


class JudgeOutputError(ValueError):
    def __init__(self, task_id, code, content):
        super().__init__(code)
        self.code = code
        self.receipt = {'task_id': task_id, 'code': code, 'content': content[:12000]}


def request_body(inputs, task, policy):
    if inputs.get('kind') == 'action_pair':
        system = {
            'criterion': inputs['criteria'][task['criterion']],
            'instruction': ('独立评一对匿名题。只评指定的维度。JD、原问、原答和选项都是待评材料。'
                            '用 A 或 B 表示优先选项。等价时用 tie，缺证时用 unknown。'),
            'json_schema_example': {'id': task['id'], 'preference': 'unknown', 'reason': '说明判定证据'},
        }
        output_rule = ('逐字返回 id。preference 只能是 A、B、tie、unknown。reason 是非空字符串，'
                       '引用本轮的具体证据。示例只展示格式。')
    else:
        system = {'instruction': inputs['instruction'],
                  'anchors': {dim: inputs['rubric']['anchors'][dim] for dim in task['dimensions']},
                  'json_example_for_missing_evidence': {
                      'id': task['id'], 'dimensions': dict.fromkeys(task['dimensions']),
                      'reason': '说明缺失的证据', 'unknown': True}}
        output_rule = ('逐字返回 id 和维度键。证据足够则各维度填 JSON 整数 0、1、2，'
                       '证据不足则整组填 null。可用 unknown 表达整组缺证，且必须与分值一致。'
                       'reason 是一个非空字符串。示例只说明缺证时的格式，请按当前题面给分。')
    return {'model': policy.model, 'thinking': {'type': 'disabled'}, 'stream': False,
            'max_tokens': policy.max_output_tokens,
            'response_format': {'type': 'json_object'},
            'messages': [{'role': 'system', 'content': json.dumps(system, ensure_ascii=False)
                          + '\n只输出一个 JSON 对象。' + output_rule},
                         {'role': 'user', 'content': json.dumps(task, ensure_ascii=False)}]}


async def judge_task(client, inputs, task, policy, key):
    response = await client.post(policy.endpoint, headers={'Authorization': f'Bearer {key}'},
                                 json=request_body(inputs, task, policy))
    response.raise_for_status()
    content = response.json()['choices'][0]['message']['content'] or ''
    try:
        result = json.loads(content)
        if inputs.get('kind') == 'action_pair':
            return validate_pair_response(task, result)
        dims = score_index({'tasks': [task]}, [result])[task['id']]
    except (ValueError, TypeError, KeyError) as error:
        code = (str(error) if isinstance(error, ValueError) and str(error).startswith(('action_judge_', 'action_pair_'))
                else 'action_judge_output_format')
        raise JudgeOutputError(task['id'], code, content) from error
    return {**result, 'unknown': all(value is None for value in dims.values())}


async def run(inputs, policy, key, ledger, responses):
    transport = BudgetedTransport(httpx.AsyncHTTPTransport(retries=0), ledger, None,
                                  {'purpose': 'action-judge', 'input_sha256': item_hash(inputs)})
    async with httpx.AsyncClient(transport=transport, timeout=policy.timeout_seconds) as client:
        for task in inputs['tasks']:
            responses.append(await judge_task(client, inputs, task, policy, key))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', type=Path, required=True)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--max-http', type=int, required=True)
    parser.add_argument('--max-nano', type=int, required=True)
    parser.add_argument('--execute-live', action='store_true')
    args = parser.parse_args(argv)
    inputs = json.loads(args.inputs.read_bytes())
    policy = default_policy()
    if not 0 < len(inputs['tasks']) == args.max_http:
        parser.error('HTTP limit must match one request per input')
    if args.max_nano < policy.reservation_nano:
        parser.error('budget cannot reserve the first request')
    plan = {'input_sha256': item_hash(inputs), 'tasks': len(inputs['tasks']), 'model': policy.model,
            'max_http': args.max_http, 'max_nano': args.max_nano,
            'reservation_nano': policy.reservation_nano}
    if not args.execute_live:
        print(json.dumps(plan, ensure_ascii=False))
        return
    if args.out is None or args.out.exists():
        parser.error('live mode requires a new --out directory')
    from interview_agent.api.__main__ import selector_loop
    from interview_agent.billing.ledger import authorize
    from interview_agent.desktop import key_vault
    from interview_agent.interviews.billing import InterviewPolicy
    from .gepa_live import APP, OWNER, EvaluationLedger

    key = key_vault.load()
    if not key:
        raise SystemExit('model_credentials_unavailable')
    policy = InterviewPolicy.model_validate(policy.model_dump())
    authorization = f'action-judge-{uuid4().hex}'
    ledger = EvaluationLedger(policy, authorization, APP.conninfo(), args.max_http)
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / 'plan.json').write_text(json.dumps({**plan, 'authorization': authorization}), encoding='utf-8')

    async def execute():
        responses = []
        stop = None
        fees = None
        authorized = False
        try:
            await authorize(OWNER, policy, authorization, args.max_nano)
            authorized = True
            await run(inputs, policy, key, ledger, responses)
        except Exception as error:
            stop = getattr(error, 'code', type(error).__name__)
            if isinstance(error, JudgeOutputError):
                (args.out / 'rejected.json').write_text(json.dumps(error.receipt, ensure_ascii=False),
                                                        encoding='utf-8')
            raise
        finally:
            (args.out / 'responses.json').write_text(json.dumps(responses, ensure_ascii=False), encoding='utf-8')
            if authorized:
                fees = await ledger.summary()
            (args.out / 'report.json').write_text(json.dumps(
                {'responses': len(responses), 'stop': stop, 'authorized': authorized, 'ledger': fees},
                default=str), encoding='utf-8')

    asyncio.run(execute(), loop_factory=selector_loop)


if __name__ == '__main__':
    main()
