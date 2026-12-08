"""Freeze paired interview questions and compare blind preferences in both orders."""

import argparse
import json
from pathlib import Path

from .real_jd import archived_json
from .reviews import item_hash


CRITERIA = {
    'quality': ('比较题面质量。岗位相关、可回答，且能结合原答检验具体设计或风险的题，应优于泛问。'
                '两题质量相当时可以平局。'),
    'priority': ('比较当前轮优先级。两题均有技术价值时，看哪一道更直接澄清原答中已经暴露、'
                 '仍未解答的关键风险。按剩余时间、已问与待覆盖内容判断。允许平局。'),
}
PREFERENCES = ('A', 'B', 'tie', 'unknown')


def prepare(cases, archived_jds, *, excluded_groups=()):
    tasks, mapping = [], {}
    ids = set()
    seen = set(excluded_groups)
    for index, case in enumerate(cases, 1):
        job = archived_jds[case['job']]
        group = job['source_url']
        if group in seen or case['job'] in seen:
            raise ValueError('action_pair_job_overlap')
        if case['id'] in ids:
            raise ValueError('action_pair_case_duplicate')
        ids.add(case['id'])
        criterion = case['criterion']
        if (criterion not in CRITERIA or len(case['options']) != 2
                or case['options'][0].strip() == case['options'][1].strip()
                or type(case['expected']) is not int or case['expected'] not in (0, 1)
                or not case['reference_reason'].strip()):
            raise ValueError('action_pair_case_invalid')
        context = {**case['context'], 'jd': job['jd']}
        alias = f'P{index:02}'
        for order, sequence in enumerate(((0, 1), (1, 0)), 1):
            task_id = f'{alias}/{order}'
            options = dict(zip(('A', 'B'), sequence, strict=True))
            tasks.append({'id': task_id, 'criterion': criterion, 'context': context,
                          'options': {label: case['options'][i] for label, i in options.items()}})
            mapping[task_id] = {'pair': alias, 'criterion': criterion, 'source_url': group,
                                'positions': options, 'expected': case['expected'],
                                'reference_reason': case['reference_reason']}
    inputs = {'kind': 'action_pair', 'criteria': CRITERIA, 'tasks': tasks}
    return inputs, {'input_sha256': item_hash(inputs), 'tasks': mapping, 'source': 'engineering_reference'}


def validate_pair_response(task, response):
    if not isinstance(response, dict) or response.get('id') != task['id']:
        raise ValueError('action_pair_response_identity')
    preference = response.get('preference')
    if preference not in PREFERENCES:
        raise ValueError('action_pair_preference_invalid')
    if not isinstance(response.get('reason'), str) or not response['reason'].strip():
        raise ValueError('action_pair_reason_missing')
    return {'id': task['id'], 'preference': preference, 'reason': response['reason']}


def assess(inputs, responses, reference, *, allow_partial=False):
    if item_hash(inputs) != reference['input_sha256']:
        raise ValueError('action_pair_reference_changed')
    tasks = {task['id']: task for task in inputs['tasks']}
    seen = {}
    for response in responses:
        identity = response.get('id')
        if identity not in tasks or identity in seen:
            raise ValueError('action_pair_response_identity')
        seen[identity] = validate_pair_response(tasks[identity], response)
    if not allow_partial and seen.keys() != tasks.keys():
        raise ValueError('action_pair_response_incomplete')
    pairs = {}
    for identity, key in reference['tasks'].items():
        pair = pairs.setdefault(key['pair'], {'criterion': key['criterion'], 'source_url': key['source_url'],
                                               'expected': key['expected'], 'orders': []})
        response = seen.get(identity)
        preference = response['preference'] if response else 'pending'
        pair['orders'].append({'id': identity, 'preference': preference,
                               'choice': key['positions'].get(preference, preference),
                               'reason': response['reason'] if response else None})

    counts = {criterion: dict.fromkeys(('pass', 'fail', 'unknown', 'pending', 'order_sensitive', 'tie'), 0)
              for criterion in CRITERIA}
    for pair in pairs.values():
        first, second = (order['choice'] for order in pair['orders'])
        if 'pending' in (first, second):
            status = 'pending'
        elif 'unknown' in (first, second):
            status = 'unknown'
        elif first != second:
            status = 'order_sensitive'
        elif first == 'tie':
            status = 'tie'
        else:
            status = 'pass' if first == pair['expected'] else 'fail'
        pair['status'] = status
        counts[pair['criterion']][status] += 1
    return {'responses': len(seen), 'pairs': pairs, 'counts': counts}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    freeze = commands.add_parser('prepare')
    for field in ('suite', 'archive-root', 'calibration', 'out'):
        freeze.add_argument('--' + field, type=Path, required=True)
    grade = commands.add_parser('assess')
    for field in ('inputs', 'reference', 'responses', 'out'):
        grade.add_argument('--' + field, type=Path, required=True)
    grade.add_argument('--allow-partial', action='store_true')
    args = parser.parse_args(argv)
    if args.command == 'prepare':
        suite = json.loads(args.suite.read_bytes())
        archive = archived_json(args.archive_root, suite['source'])
        groups = json.loads(args.calibration.read_bytes())['groups']
        inputs, reference = prepare(suite['cases'], {row['id']: row for row in archive['cases']},
                                    excluded_groups=groups)
        args.out.mkdir(parents=True, exist_ok=False)
        for name, value in (('inputs', inputs), ('reference', reference)):
            with (args.out / f'{name}.json').open('x', encoding='utf-8') as stream:
                json.dump(value, stream, ensure_ascii=False, indent=2)
        print(json.dumps({'pairs': len(suite['cases']), 'requests': len(inputs['tasks'])}))
    else:
        inputs, responses, reference = (json.loads(getattr(args, field).read_bytes())
                                        for field in ('inputs', 'responses', 'reference'))
        report = assess(inputs, responses, reference, allow_partial=args.allow_partial)
        with args.out.open('x', encoding='utf-8') as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
        print(json.dumps(report['counts']))


if __name__ == '__main__':
    main()
