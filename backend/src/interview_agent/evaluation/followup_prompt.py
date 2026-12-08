"""Compare registered answer-decision prompts through the real SDK and fixed local replies."""

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import httpx

from interview_agent.api.__main__ import selector_loop
from interview_agent.interviews.agent import ScriptedInterviewer, interview, system_prompt_for
from interview_agent.interviews.billing import default_interview_policy
from interview_agent.interviews.catalog import pack
from interview_agent.interviews.contracts import question_payload
from interview_agent.interviews.followup_prompts import INSTRUCTIONS, instruction_sha256
from interview_agent.interviews.followups import ADAPTIVE_VERSION, ADAPTIVE_SOURCE, EXPERIMENTAL_ADAPTIVE_VERSION
from interview_agent.runtime.deepseek import BudgetedTransport, DeepSeekProvider

from .__main__ import write
from .reviews import item_hash
from .suite import sha


VERSIONS = (ADAPTIVE_VERSION, EXPERIMENTAL_ADAPTIVE_VERSION)
PREFIX = 'replay-prefix'
ROUNDS = 4
SPLITS = ('development', 'validation', 'holdout')


def load(directory):
    manifest = json.loads((directory / 'manifest.json').read_bytes())
    names = ('cases.jsonl', 'oracles.jsonl')
    if manifest['sha256'] != {name: sha(directory / name) for name in names}:
        raise ValueError('followup_suite_checksum_mismatch')
    cases, rows = ([json.loads(line) for line in (directory / name).read_text(encoding='utf-8').splitlines()
                    if line.strip()] for name in names)
    oracles = {row['id']: row for row in rows}
    if len(rows) != len(oracles) or len(cases) != len(oracles) or {case['id'] for case in cases} != oracles.keys():
        raise ValueError('followup_suite_case_mismatch')
    families = {}
    for case in cases:
        if case['split'] not in SPLITS or families.setdefault(case['family'], case['split']) != case['split']:
            raise ValueError('followup_suite_split_leak')
    if manifest['splits'] != {split: sum(case['split'] == split for case in cases) for split in SPLITS}:
        raise ValueError('followup_suite_split_mismatch')
    return manifest, cases, oracles


def scope_for(case):
    role = 'ai-application'
    base = pack(role)
    first = {'id': str(uuid5(NAMESPACE_URL, case['id'] + ':question')), 'topic_id': PREFIX,
             'question_id': PREFIX + '-base', 'kind': 'base', 'text': case['question'],
             'assisted': False, 'fact_id': None}
    parent = {'title': '当前技术问题', 'base': case['question'], 'probe': case['probe'], 'retest': '', 'url': '',
              'reference': '只根据给定场景说明决策、能核对的观察和未知边界。'}
    return {
        'policy': {'role': role, 'mode': 'interview', 'profile': 'full', 'version': 'ja05-policy-v1',
                   'max_questions': case.get('cap', 12), 'adaptive_followup_version': ADAPTIVE_VERSION},
        'pack': {**base, 'topics': {PREFIX: parent, **base['topics']},
                 'topic_order': [PREFIX, *base['topic_order']]},
        'target': {'kind': 'user_jd', 'text': case['jd']}, 'training_context': {'jd_text': case['jd']},
        'facts': [], 'prior_observations': [], 'assisted_topics': [], 'question_history': [first],
        'remaining_seconds': 2400, 'current_question': first,
        'answer': {'id': str(uuid5(NAMESPACE_URL, case['id'] + ':answer')), 'text': case['answer'],
                   'assisted': False, 'question_id': first['id'], 'topic_id': PREFIX},
    }


class LocalLedger:
    """SDK protocol stand-in. It cannot spend or access application billing tables."""

    def __init__(self, before_request=None):
        self.policy = default_interview_policy()
        self.reserved = 0
        self.settled = 0
        self.before_request = before_request

    async def reserve(self, *_args):
        if self.before_request is not None:
            self.before_request()
        self.reserved += 1
        return f'mock-{self.reserved}'

    async def settle(self, _call, *, usage=None, **_kwargs):
        self.settled += 1
        return bool(usage)


def pop_wire_choices(body):
    """Remove the experimental field before comparing the decoded SDK bodies."""
    [message] = [message for message in body['messages'] if message['role'] == 'user']
    view = json.loads(message['content'])
    comparison = (view.get('current_topic') or {}).get('followup_comparison') or {}
    message['content'] = view
    return comparison.pop('choices', None)


async def replay(scope, oracle, version, *, instruction=None, fixture=None, before_request=None,
                 show_decision_choices=False, capture_first=None):
    bodies, wire_sizes = [], []
    ledger = LocalLedger(before_request)

    async def admitted():
        return None

    scripted = ScriptedInterviewer(scope, admitted, prefill_scope=True)
    fixture = fixture or oracle['fixture']
    if fixture != 'finish':
        scripted.decision = scripted.decision.model_copy(update={'topic_id': PREFIX, 'question_id': PREFIX + '-probe'})

    async def respond(request):
        wire_sizes.append(len(request.content))
        bodies.append(json.loads(request.content))
        response = await scripted.complete([], [])
        calls = []
        for call in response.tool_calls:
            arguments = dict(call.arguments)
            if call.name == 'submit_interview_action' and fixture in ('adaptive', 'bad_quote'):
                arguments['adaptive_followup'] = {'answer_id': scope['answer']['id'],
                                                  'answer_quote': oracle['quote'], 'question': oracle['question']}
            calls.append({'id': call.id, 'type': 'function', 'function': {
                'name': call.name, 'arguments': json.dumps(arguments, ensure_ascii=False)}})
        return httpx.Response(200, json={'id': f'followup-shim-{len(bodies)}', 'object': 'chat.completion',
            'created': 1, 'model': ledger.policy.model, 'choices': [{'index': 0, 'finish_reason': 'tool_calls',
            'message': {'role': 'assistant', 'content': '', 'tool_calls': calls}}],
            'usage': {'prompt_tokens': 4, 'completion_tokens': 4, 'total_tokens': 8}})

    prompt = system_prompt_for(scope, prefill_scope=True, max_rounds=ROUNDS, answer_prompt_version=version,
                               answer_prompt_text=instruction)
    provider = DeepSeekProvider('offline-not-a-key', BudgetedTransport(httpx.MockTransport(respond), ledger, None, scope),
                                system_prompt=prompt)
    try:
        decision = await interview(scope, provider, asyncio.Event(), prefill_scope=True, max_rounds=ROUNDS,
                                   show_decision_choices=show_decision_choices)
    finally:
        await provider.aclose()
    question = question_payload(scope, decision) if decision.action != 'finish' else None
    if ledger.reserved != len(bodies) or ledger.settled != len(bodies):
        raise ValueError('followup_mock_ledger_mismatch')
    system = next(message['content'] for message in bodies[0]['messages'] if message['role'] == 'system')
    if system != prompt:
        raise ValueError('followup_prompt_wire_mismatch')
    if capture_first is not None:
        capture_first(bodies[0])
    applied = instruction if instruction is not None else INSTRUCTIONS[version]
    comparable = [{**body, 'messages': [
        {**message, 'content': message['content'].replace(applied, '\n[answer-decision]', 1)}
        if message['role'] == 'system' else message for message in body['messages']]}
        for body in bodies]
    return {'version': version, 'prompt_sha256': sha256(system.encode()).hexdigest(),
            'first_wire_sha256': item_hash(comparable[0]),
            'instruction_applied': applied in system, 'unchanged_wire_sha256': item_hash(comparable),
            'action': decision.action, 'question': question, 'tool_trace': decision.tool_log,
            'sdk_requests': len(bodies), 'request_bytes': wire_sizes}


async def evaluate(cases, oracles, splits):
    rows, review, key = [], [], {}
    for case in cases:
        if case['split'] not in splits:
            continue
        scope = scope_for(case)
        oracle = oracles[case['id']]
        first, second = [await replay(scope, oracle, version) for version in VERSIONS]
        if first['unchanged_wire_sha256'] != second['unchanged_wire_sha256']:
            raise ValueError('followup_pair_has_other_wire_changes')
        for result in (first, second):
            question = result['question'] or {}
            if ((question.get('source') == ADAPTIVE_SOURCE) != (oracle['fixture'] == 'adaptive')
                    or (result['action'] == 'finish') != (oracle['fixture'] == 'finish')):
                raise ValueError(f"followup_protocol_mismatch:{case['id']}:{result['version']}")
            if oracle['fixture'] in ('bad_quote', 'registered') and question.get('question_id') != PREFIX + '-probe':
                raise ValueError(f"followup_registered_fallback_mismatch:{case['id']}")
            if result['instruction_applied'] != (oracle['fixture'] != 'finish'):
                raise ValueError('followup_instruction_scope_mismatch')
        arms = [first, second] if len(rows) % 2 == 0 else [second, first]
        alias = f'Q{len(rows) + 1:02}'
        key[alias] = {'case_id': case['id'], 'X': arms[0]['version'], 'Y': arms[1]['version']}
        review.append({'id': alias, 'jd': case['jd'], 'previous_question': case['question'], 'answer': case['answer'],
                       'X': (arms[0]['question'] or {}).get('text') or '结束',
                       'Y': (arms[1]['question'] or {}).get('text') or '结束', 'decision': 'pending'})
        rows.append({'case': case['id'], 'split': case['split'], 'input_sha256': item_hash(scope),
                     'fixture': oracle['fixture'], 'arms': [first, second]})
    return rows, review, key


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite', type=Path, required=True)
    parser.add_argument('--split', choices=SPLITS, action='append')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    manifest, cases, oracles = load(args.suite)
    splits = args.split or ['development', 'validation']
    rows, review, key = asyncio.run(evaluate(cases, oracles, splits), loop_factory=selector_loop)
    summary = {'measurement': 'offline_sdk_protocol', 'fixture_origin': manifest['origin'],
               'suite': manifest, 'selected_splits': splits, 'pairs': len(rows),
               'instruction_sha256': {version: instruction_sha256(version) for version in VERSIONS},
               'sdk_requests': sum(arm['sdk_requests'] for row in rows for arm in row['arms']),
               'provider_http': 0, 'human_reviews': 0}
    args.out.mkdir(parents=True, exist_ok=False)
    write(args.out / 'report.json', {'summary': summary, 'cases': rows})
    write(args.out / 'blind-review.json', review)
    write(args.out / 'review-key.json', key)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    main()
