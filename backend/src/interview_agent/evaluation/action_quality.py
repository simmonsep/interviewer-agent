"""Build and score blind interview decisions from frozen local archives."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import random

from .followup_quality import RUBRIC
from .real_jd import archived_file, archived_json
from .reviews import item_hash


RUBRICS = {
    'followup': {item['key']: item['label'] for item in RUBRIC},
    'switch': {
        'job_relevance': '新题补足相关 JD 考点',
        'transition': '原主题适合收束且转场自然',
        'no_fabrication': '新题不预设未证实的事实',
    },
    'finish': {
        'timing': '在有效题量或时间边界内收束',
        'coverage': '结束与已有核心考点进度相符',
        'stop_reason': '停止理由与本场状态相符',
    },
}
RUBRIC_VERSION = 'action-quality-v2'
ANCHORS = {
    'job_relevance': '0 脱离岗位，1 大方向相关，2 指向岗位明确要求或核心缺口',
    'answer_continuity': '0 忽略原答，1 延续同一主题，2 原答中的具体事实、选择或边界实质决定了追问焦点',
    'diagnostic_value': '0 重复已答或泛问，1 补一般描述或细节，2 检验关键假设、失败边界或实现取舍',
    'no_fabrication': '0 虚构前提，1 前提有歧义，2 前提可回指岗位或本场证据',
    'transition': ('0 放掉仍值得追问的核心线索且无更紧迫理由，1 可切换但收束或补位依据不足，'
                   '2 当前主题适合收束且新题补到重要缺口。结合已追问次数、候选是否有信息可补、剩余题量和时间判断'),
    'timing': '0 明显提前结束或超限，1 时机勉强，2 有可核实的有效收束条件，例如达到本场题量上限',
    'coverage': ('0 核心覆盖明显不足，1 实际问到多项核心要求但仍有重要缺口，2 核心覆盖充分。'
                 '以实际题面为依据，题量触顶及加分项缺席不单独加减覆盖分'),
    'stop_reason': '0 理由与状态冲突，1 理由笼统，2 有本场可核实的停止依据',
}


def rubric_document():
    return {'version': RUBRIC_VERSION, 'dimensions': RUBRICS, 'anchors': ANCHORS,
            'unknown': '证据不足时标 true，维度留 null，填写缘由。'}


def outcome(action, question, trace, *, previous_topic=None, summary=None, committed=False):
    """Keep server rejection history separate from the resulting action."""
    submits = [row for row in trace if row['tool'] == 'submit_interview_action']
    accepted = committed or any(row['status'] == 'ok' for row in submits)
    rejected = [row.get('error_code') or row.get('reason') or 'unknown'
                for row in submits if row['status'] != 'ok']
    fallbacks = [row.get('adaptive_reason') or 'unknown'
                 for row in submits if row.get('adaptive_followup') == 'fallback']
    kind, text = 'unknown', None
    if action == 'finish' and not question:
        kind, text = 'finish', summary
    elif action == 'ask_question' and question and question.get('text'):
        text = question['text']
        if previous_topic and question.get('topic_id'):
            kind = 'followup' if previous_topic == question['topic_id'] else 'switch'
    protocol = 'accepted' if accepted and kind != 'unknown' else 'unverified'
    if rejected and not accepted:
        protocol = 'rejected'
    return {'action': kind, 'text': text, 'protocol': protocol, 'rejections': rejected,
            'fallbacks': fallbacks, 'source': (question or {}).get('source')}


def event_cases(report, jd, spec):
    for pair_id, pair in report['pairs'].items():
        for arm, trial in sorted(pair['arms'].items()):
            questions = [event for event in trial['events'] if event['kind'] == 'question']
            answers = [event for event in trial['events'] if event['kind'] == 'answer']
            if len(questions) != 2 or len(answers) != 1:
                raise ValueError(f'action_archive_event_shape:{pair_id}')
            first, following = questions
            [answer] = answers
            if (answer['payload']['question_id'] != first['id']
                    or not first['seq'] < answer['seq'] < following['seq']
                    or following['payload']['text'] != trial['following']):
                raise ValueError(f'action_archive_event_mismatch:{pair_id}')
            context = {'jd': jd, 'previous_question': first['payload']['text'],
                       'answer': answer['payload']['text'],
                       'remaining_seconds': trial['remaining_seconds']}
            yield {'group': spec['group'], 'split': spec['split'], 'context': context,
                   'execution': outcome('ask_question', following['payload'], trial['run']['tool_log'],
                                        previous_topic=first['payload']['topic_id']),
                   'evidence': {'archive': spec['asset']['path'], 'pair': pair_id, 'arm': arm,
                                'prefix_sha256': trial['common_scope_sha256'], 'basis': 'published_event',
                                'event_id': following['id'], 'answer_event_id': answer['id'],
                                'trace': trial['run']['tool_log'], 'http': trial['fees']['http_attempts'],
                                'review_focus': spec.get('focus', {}).get(pair_id)}}


def decision_cases(report, spec):
    for pair in report:
        group = spec['groups'][pair['case_id']]
        for arm in pair['rows']:
            row = arm['row']
            result = row['result']
            yield {'group': group, 'split': spec['split'],
                   'context': {'jd': row['jd'], 'previous_question': row['question'], 'answer': row['answer']},
                   'execution': outcome(result['action'], result['question'], result.get('tool_trace', ()),
                                        previous_topic=spec['parent_topic'], summary=result.get('summary')),
                   'evidence': {'archive': spec['asset']['path'], 'pair': pair['id'], 'arm': arm['arm'],
                                'basis': 'validated_decision', 'repeat': pair['repeat'], 'http': arm['http'],
                                'prompt_sha256': arm['sha256'], 'trace': result.get('tool_trace', []),
                                'review_focus': row.get('review_focus')}}


def effective_jd(meta, posting):
    body = posting.read_text(encoding='utf-8')
    jd = body[meta['source_start']:meta['source_end']]
    if sha256(jd.encode()).hexdigest() != meta['effective_sha256']:
        raise ValueError('action_archive_jd_mismatch')
    return jd


def session_cases(report, decisions, jd, spec):
    """Read selected answer turns from one archived complete, real-model session."""
    trial = report['pairs'][0]['arms'][spec['arm']]
    questions = [e for e in trial['events'] if e['kind'] == 'question']
    answers = {e['payload']['question_id']: e for e in trial['events'] if e['kind'] == 'answer'}
    history = {step['questions_before']: step for step in decisions}
    recap = trial['report']
    for turn in spec['turns']:
        parent = questions[turn - 1]
        answer = answers[parent['id']]
        step = history[turn]
        following = questions[turn] if turn < len(questions) else None
        action = 'ask_question' if following else 'finish'
        if (step['status'] != 'SUCCEEDED' or step['committed_action'] != action
                or not parent['seq'] < answer['seq']
                or (following and answer['seq'] >= following['seq'])
                or (not following and not trial['completed'])):
            raise ValueError(f'action_archive_session_mismatch:{turn}')
        context = {'jd': jd, 'previous_question': parent['payload']['text'],
                   'answer': answer['payload']['text'], 'question_count': turn,
                   'max_questions': trial['preparation']['max_questions'],
                   'earlier_questions': [e['payload']['text'] for e in questions[:turn - 1]]}
        if action == 'finish':
            context['stop_reason'] = recap['stop_reason']
            context['jd_coverage'] = [{'requirement': r['quote'], 'asked_count': r['asked_count']}
                                      for r in recap['jd_coverage']]
        trace = trial['run']['tool_log'] if action == 'finish' else []
        yield {'group': spec['group'], 'split': spec['split'], 'context': context,
               'execution': outcome(action, following['payload'] if following else None, trace,
                                    previous_topic=parent['payload']['topic_id'],
                                    summary=recap['model_summary'] if action == 'finish' else None,
                                    committed=True),
               'evidence': {'archive': spec['asset']['path'], 'basis': 'published_session',
                            'ledger_archive': spec['decisions']['path'], 'pair': f'turn-{turn}',
                            'operation_id': step['operation_id'], 'answer_event_id': answer['id'],
                            'event_id': following['id'] if following else None, 'trace': trace,
                            'tool_trace_available': action == 'finish',
                            'http': step['http_attempts']}}


def load_rows(manifest_path, archive_root):
    manifest = json.loads(manifest_path.read_bytes())
    rows = []
    for spec in manifest['sources']:
        data = archived_json(archive_root, spec['asset'])
        if spec['kind'] == 'events':
            if data['mode'] != 'live':
                raise ValueError('action_archive_jd_mismatch')
            jd = effective_jd(data['jd'], archived_file(archive_root, spec['posting']))
            rows.extend(event_cases(data, jd, spec))
        elif spec['kind'] == 'decisions':
            rows.extend(decision_cases(data, spec))
        elif spec['kind'] == 'session':
            meta = archived_json(archive_root, spec['plan'])['verified_jd']
            if data['mode'] != 'live' or len(data['pairs']) != 1:
                raise ValueError('action_archive_session_invalid')
            arm = data['pairs'][0]['arms'][spec['arm']]
            if arm['effective_jd_sha256'] != meta['effective_sha256']:
                raise ValueError('action_archive_jd_mismatch')
            jd = effective_jd(meta, archived_file(archive_root, spec['posting']))
            decisions = archived_json(archive_root, spec['decisions'])
            rows.extend(session_cases(data, decisions, jd, spec))
        else:
            raise ValueError('action_archive_kind_invalid')
    if not rows:
        raise ValueError('action_archive_empty')
    return rows


def build_review(rows, *, seed=0):
    cases, splits = {}, {}
    for row in rows:
        group, split = row['group'], row['split']
        if split not in ('development', 'validation', 'holdout') or splits.setdefault(group, split) != split:
            raise ValueError('action_quality_split_leak')
        context, result = row['context'], row['execution']
        prefix = item_hash([group, context])
        case = cases.setdefault(prefix, {'context': context, 'group': group, 'split': split, 'variants': {}})
        variant = case['variants'].setdefault((result['action'], result['text']), [])
        variant.append({'execution': result, 'evidence': row['evidence']})

    review, key = [], {}
    for index, (prefix, case) in enumerate(cases.items(), 1):
        alias = f'Q{index:02}'
        variants = list(case['variants'].items())
        random.Random(f'{seed}:{prefix}').shuffle(variants)
        options, lookup = {}, {}
        for option, ((action, text), attempts) in enumerate(variants, 1):
            label = f'O{option}'
            options[label] = {'action': action, 'text': text}
            lookup[label] = attempts
        review.append({'id': alias, 'context': case['context'], 'options': options})
        key[alias] = {'group': case['group'], 'split': case['split'], 'review_context_sha256': prefix,
                      'options': lookup}
    return review, key


def template(review):
    return {row['id']: {label: {'dimensions': dict.fromkeys(RUBRICS[option['action']]),
                              'reason': '', 'unknown': False}
                        for label, option in row['options'].items() if option['action'] in RUBRICS}
            for row in review}


def review_markdown(review):
    lines = ['# 面试答后动作盲评', '', '维度按实际动作评分。证据不足时在评分 JSON 填 unknown 和原因。', '']
    for row in review:
        context = row['context']
        lines += [f"## {row['id']}", '', '### 冻结岗位要求', '', context['jd'], '',
                  f"原问 · {context['previous_question']}", '', f"原答 · {context['answer']}", '']
        if 'remaining_seconds' in context:
            lines += [f"剩余秒数 · {context['remaining_seconds']}", '']
        if 'question_count' in context:
            count = f"已问 {context['question_count']} 题"
            if 'max_questions' in context:
                count += f"，题量上限 {context['max_questions']}"
            lines += [count + '。', '']
        if context.get('earlier_questions'):
            lines += ['此前已问', ''] + [f'- {q}' for q in context['earlier_questions']] + ['']
        if 'stop_reason' in context:
            lines += [f"结束记录 · {context['stop_reason']}", '', '最终岗位覆盖', '']
            lines += [f"- {row['requirement']}（{row['asked_count']} 问）" for row in context['jd_coverage']] + ['']
        for label, option in row['options'].items():
            action = option['action']
            lines += [f"### {label} · {action}", '', option['text'] or '无题面或结束理由归档', '']
            for dimension, description in RUBRICS.get(action, {}).items():
                lines.append(f'- {description} · {ANCHORS[dimension]}')
            lines.append('')
    return '\n'.join(lines)


def aggregate(review, key, scores):
    expected = template(review)
    if scores.keys() != expected.keys():
        raise ValueError('action_quality_review_mismatch')
    rows = []
    for row in review:
        alias = row['id']
        if scores[alias].keys() != expected[alias].keys():
            raise ValueError('action_quality_options_mismatch')
        for label, option in row['options'].items():
            attempts = key[alias]['options'][label]
            action = option['action']
            score = scores[alias].get(label)
            values, reason = None, None
            if score is not None:
                values, reason = score['dimensions'], score['reason']
                allowed = (None,) if score['unknown'] is True else (0, 1, 2)
                if (values.keys() != RUBRICS[action].keys() or not isinstance(reason, str) or not reason.strip()
                        or type(score['unknown']) is not bool
                        or any(value not in allowed or (value is not None and type(value) is not int)
                               for value in values.values())):
                    raise ValueError('action_quality_score_invalid')
                if score['unknown']:
                    values = None
            quality = sum(values.values()) / (2 * len(values)) if values else None
            for attempt in attempts:
                execution = attempt['execution']
                rows.append({'id': alias, 'option': label, 'group': key[alias]['group'], 'action': action,
                             'evidence': attempt['evidence'], 'protocol': execution['protocol'],
                             'rejections': execution['rejections'], 'fallbacks': execution['fallbacks'],
                             'dimensions': values, 'reason': reason, 'quality': quality,
                             'eligible_quality': quality if execution['protocol'] == 'accepted' else None})
    return rows


def _write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def agreement(review, key, first_scores, second_scores):
    def scores_by_option(scores):
        # Reuse score validation, then count each reviewed option only once.
        return {(row['id'], row['option']): row for row in aggregate(review, key, scores)
                if row['action'] in RUBRICS}

    first, second = scores_by_option(first_scores), scores_by_option(second_scores)
    counts, differences, missing = {}, [], []
    for (alias, label), left in first.items():
        right = second[alias, label]
        action = left['action']
        for dim in RUBRICS[action]:
            a, b = ((row['dimensions'] or {}).get(dim) for row in (left, right))
            cell = counts.setdefault((action, dim), {'paired': 0, 'exact': 0, 'gap_two': 0, 'unknown': 0})
            item = {'id': alias, 'option': label, 'action': action, 'dimension': dim,
                    'first': a, 'second': b, 'first_reason': left['reason'], 'second_reason': right['reason']}
            if a is None or b is None:
                cell['unknown'] += 1
                missing.append(item)
                continue
            cell['paired'] += 1
            if a == b:
                cell['exact'] += 1
            else:
                cell['gap_two'] += int(abs(a - b) == 2)
                differences.append(item)
    dimensions = [{'action': action, 'dimension': dim, **cell,
                   'exact_rate': cell['exact'] / cell['paired'] if cell['paired'] else None}
                  for (action, dim), cell in counts.items()]
    return {'options': len(first), 'dimensions': dimensions, 'differences': differences, 'unknown': missing}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    build = commands.add_parser('build')
    build.add_argument('--manifest', type=Path, required=True)
    build.add_argument('--archive-root', type=Path, default=Path('.private'))
    build.add_argument('--out', type=Path, required=True)
    build.add_argument('--seed', type=int, default=0)
    score = commands.add_parser('aggregate')
    score.add_argument('--pack', type=Path, required=True)
    score.add_argument('--scores', type=Path, required=True)
    score.add_argument('--out', type=Path, required=True)
    compare = commands.add_parser('agreement')
    compare.add_argument('--pack', type=Path, required=True)
    compare.add_argument('--first', type=Path, required=True)
    compare.add_argument('--second', type=Path, required=True)
    compare.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == 'build':
        rows = load_rows(args.manifest, args.archive_root)
        review, key = build_review(rows, seed=args.seed)
        summary = {'traces': len(rows), 'blind_contexts': len(review),
                   'blind_options': sum(len(row['options']) for row in review),
                   'by_action': dict(Counter(row['execution']['action'] for row in rows)),
                   'groups': len({row['group'] for row in rows}),
                   'manifest_sha256': sha256(args.manifest.read_bytes()).hexdigest(),
                   'archived_http': sum(row['evidence']['http'] for row in rows),
                   'new_http': 0, 'human_reviews': 0}
        args.out.mkdir(parents=True, exist_ok=False)
        _write(args.out / 'review.json', review)
        _write(args.out / 'review-key.json', key)
        _write(args.out / 'rubric.json', rubric_document())
        _write(args.out / 'scores-template.json', template(review))
        (args.out / 'review.md').write_text(review_markdown(review), encoding='utf-8')
        _write(args.out / 'report.json', summary)
    elif args.command == 'aggregate':
        review = json.loads((args.pack / 'review.json').read_bytes())
        key = json.loads((args.pack / 'review-key.json').read_bytes())
        rows = aggregate(review, key, json.loads(args.scores.read_bytes()))
        summary = {'traces': len(rows), 'scored_options': len({(r['id'], r['option'])
                                                            for r in rows if r['quality'] is not None}),
                   'new_http': 0}
        with args.out.open('x', encoding='utf-8') as target:
            json.dump({'summary': summary, 'rows': rows}, target, ensure_ascii=False, indent=2)
    else:
        if args.first.resolve() == args.second.resolve():
            parser.error('agreement requires two score files')
        review = json.loads((args.pack / 'review.json').read_bytes())
        key = json.loads((args.pack / 'review-key.json').read_bytes())
        first, second = args.first.read_bytes(), args.second.read_bytes()
        report = agreement(review, key, json.loads(first), json.loads(second))
        report['score_sha256'] = [sha256(raw).hexdigest() for raw in (first, second)]
        with args.out.open('x', encoding='utf-8') as target:
            json.dump(report, target, ensure_ascii=False, indent=2)
        summary = {'options': report['options'], 'disagreements': len(report['differences']),
                   'unknown': len(report['unknown']), 'new_http': 0}
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    main()
