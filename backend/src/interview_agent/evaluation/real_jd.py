"""Replay reporting for locally archived real-JD comparisons without provider calls."""

import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path

from .__main__ import write
from .suite import sha


DIMENSIONS = ('relevance', 'depth', 'premise', 'continuity')


def private_path(root, relative):
    root = root.resolve()
    path = (root / relative).resolve()
    if path == root or not path.is_relative_to(root):
        raise ValueError('real_jd_private_path_required')
    return path


def archived_file(root, asset):
    path = private_path(root, asset['path'])
    if sha(path) != asset['sha256']:
        raise ValueError(f"real_jd_archive_changed: {asset['path']}")
    return path


def archived_json(root, asset):
    return json.loads(archived_file(root, asset).read_bytes())


def with_replacement(root, manifest, argument):
    """Use a new live receipt for one scenario without inheriting the previous scoring."""
    scenario, separator, path = argument.partition('=')
    if not separator or not path:
        raise ValueError('real_jd_replacement_requires_case_and_run_directory')
    [original] = [spec for spec in manifest['runs'] if spec['id'] == scenario]
    directory = private_path(root, Path(path).resolve())
    files = {}
    for key, asset in original['files'].items():
        if key == 'blind_review':
            continue
        file = private_path(root, directory / Path(asset['path']).name)
        files[key] = {'path': file.relative_to(root.resolve()).as_posix(), 'sha256': sha(file)}
    replacement = {key: value for key, value in original.items() if key != 'review'} | {'files': files}
    return {**manifest, 'runs': [replacement if spec['id'] == scenario else spec for spec in manifest['runs']]}


def citation_counts(events, report):
    if report is None:
        return None
    questions = {event['id']: event['payload'] for event in events if event['kind'] == 'question'}
    counts = {}
    for field in ('public_references', 'experience_references'):
        for citation in report.get(field, []):
            ids = citation['question_event_ids']
            if not ids or not set(ids) <= questions.keys():
                raise ValueError('real_jd_citation_not_linked_to_question')
            if citation['origin'] == 'wiki_reused' and any(
                questions[identity].get('wiki') != citation['wiki'] for identity in ids
            ):
                raise ValueError('real_jd_citation_wiki_version_mismatch')
            counts.setdefault(citation['origin'], set()).update(ids)
    return {origin: len(ids) for origin, ids in counts.items()}


def attempt(case, arm, observed, questions_expected, original_query=None):
    events = observed['events']
    questions = [event for event in events if event['kind'] == 'question']
    answers = [event for event in events if event['kind'] == 'answer']
    if len(questions) != questions_expected or len(answers) != questions_expected - 1:
        raise ValueError('real_jd_published_event_count_mismatch')
    if answers and answers[0]['payload']['question_id'] != questions[0]['id']:
        raise ValueError('real_jd_answer_question_mismatch')
    kinds = [event['payload']['source'] for event in questions]
    next_action = None
    if answers:
        first, following = (event['payload'] for event in questions)
        if following['source'] == 'answer_followup':
            if (following['parent_question_id'] != questions[0]['id']
                    or following['adaptive_followup']['answer_id'] != answers[0]['id']):
                raise ValueError('real_jd_followup_evidence_mismatch')
            next_action = 'adaptive_followup'
        elif first['topic_id'] == following['topic_id'] and following['kind'] == 'probe':
            next_action = 'registered_probe'
        else:
            next_action = 'next_question'
    calls = observed.get('search_http', [])
    searches = [call for call in calls if call['kind'] == 'search']
    posts = sum(call['kind'] == 'post' for call in calls)
    original_requests = None
    if original_query is not None:
        original_requests = sum(call['query'] == original_query for call in searches)
        audit = observed['search_audit']
        if (audit['original_query_requests'], audit['total_requests'], audit['post_requests']) != (
            original_requests, len(searches), posts,
        ):
            raise ValueError('real_jd_query_trace_mismatch')
    experience = observed.get('experience_attribution', {})
    reference = observed.get('reference_attribution', {})
    cited = citation_counts(events, observed.get('report'))
    if 'questions_cited' in reference and reference['questions_cited'] != (cited or {}).get('current_preparation', 0):
        raise ValueError('real_jd_official_reference_count_mismatch')
    return {
        'case': case, 'arm': arm, 'questions': len(questions), 'answers': len(answers),
        'opening_source': kinds[0], 'opening_mode': 'fixed_scripted' if 'following' in observed else 'live',
        'asked_by_source': dict(Counter(kinds)), 'after_answer': next_action,
        'experience_passages_delivered': experience.get('delivered_passages'),
        'official_scope_deliveries': reference.get('scope_deliveries'),
        'cited_questions_by_origin': cited,
        'search_requests': len(searches), 'post_reads': posts, 'original_query_requests': original_requests,
    }


def review_scores(rows, layout, attempts):
    by_arm = {(item['case'], item['arm']): item for item in attempts}
    seen = set()
    review = []
    for row in rows:
        case, label, index = (row[key] for key in ('case', 'label', 'question'))
        identity = (case, label, index)
        scores = row['scores']
        arm = layout[case][label]
        if (identity in seen or not 1 <= index <= by_arm[(case, arm)]['questions']
                or set(scores) != set(DIMENSIONS)
                or any(value is not None and (type(value) is not int or not 0 <= value <= 2)
                       for value in scores.values())):
            raise ValueError('real_jd_review_mapping_invalid')
        seen.add(identity)
        review.append({**row, 'arm': arm})
    return review


def analyze_run(root, spec, job):
    files = spec['files']
    report = archived_json(root, files['report'])
    if report['mode'] != 'live' or report.get('stop'):
        raise ValueError(f"real_jd_incomplete_live_receipt: {spec['id']}")
    followup = spec['kind'] == 'followup'
    search = spec['kind'] == 'search'
    if followup:
        jd = report['jd']
        response_policy = 'fixed_answer_scenarios'
        layout = archived_json(root, files['layout'])
        cases = report['pairs']
        fees = {'interview': report['fees']}
    else:
        plan = archived_json(root, files['plan'])
        jd = plan['verified_jd']
        response_policy = plan['candidate_response_policy']
        [pair] = report['pairs']
        case = pair['case_id']
        cases = {case: pair}
        layout = {case: dict(zip(('X', 'Y'), pair['review_order'], strict=True))}
        fees = archived_json(root, files['fees'])
    if jd['job_id'] != job['job_id'] or jd['effective_sha256'] != job['effective_sha256']:
        raise ValueError(f"real_jd_receipt_input_mismatch: {spec['id']}")

    attempts = []
    case_baselines = {}
    for case, pair in cases.items():
        arms = pair['arms']
        original_query = (arms['A']['search_audit']['search_target'][2] if search else None)
        hash_key = 'common_scope_sha256' if followup else 'preparation_input_sha256'
        if spec['kind'] == 'wiki':
            hash_key = 'common_input_sha256'
        hashes = {arm['search_audit']['baseline_sha256'] if search else arm[hash_key] for arm in arms.values()}
        if len(hashes) != 1 or set(arms) != set(spec['arms']):
            raise ValueError(f"real_jd_comparison_input_mismatch: {spec['id']}")
        case_baselines[case] = hashes.pop()
        attempts.extend(attempt(case, label, arm, spec['questions_per_arm'], original_query)
                        for label, arm in arms.items())

    search_total = sum(row['search_requests'] for row in attempts)
    post_total = sum(row['post_reads'] for row in attempts)
    traffic = report['search_http']
    if isinstance(traffic, int):
        traffic = {'search': traffic}
    if (search_total, post_total) != (traffic.get('search', 0), traffic.get('post', 0)):
        raise ValueError(f"real_jd_request_total_mismatch: {spec['id']}")
    model_http = sum(fee['http_attempts'] for fee in fees.values())
    billed_nano = sum(fee['accounted_upper_nano'] for fee in fees.values())
    if not followup and (model_http, billed_nano) != (report['model_http'], report['accounted_upper_nano']):
        raise ValueError(f"real_jd_ledger_mismatch: {spec['id']}")

    scores = []
    if 'review' in spec:
        archived_file(root, files['blind_review'])
        scores = review_scores(spec['review'], layout, attempts)
    duplicates = (sum(row['original_query_requests'] for row in attempts if row['arm'] != 'A')
                  if search else None)
    return {
        'id': spec['id'], 'kind': spec['kind'], 'job_id': jd['job_id'], 'case_baselines': case_baselines,
        'jd_effective_sha256': jd['effective_sha256'], 'candidate_response_policy': response_policy,
        'measurement': 'archived_live', 'receipt': files['report'], 'attempts': attempts,
        'semantic_review': ({'reviewer': 'executing_agent_blind_initial_review', 'rows': scores,
                             'artifact': files['blind_review']} if scores else None),
        'search_requests': search_total, 'post_reads': post_total, 'duplicate_query_requests': duplicates,
        'model_http': model_http, 'model_accounted_upper_nano': billed_nano,
        'usage_known': all(fee['usage_status'] == 'known' for fee in fees.values()),
    }


def evaluate(root, manifest):
    if manifest['split'] != 'development':
        raise ValueError('real_jd_requires_development_split')
    jobs = archived_json(root, manifest['jobs'])['samples']
    cases = [analyze_run(root, spec, jobs[spec['sample']]) for spec in manifest['runs']]
    by_id = {run['id']: run for run in cases}
    if len(by_id) != len(cases):
        raise ValueError('real_jd_duplicate_run_id')
    before, after = (by_id[key] for key in manifest['search_comparison'])
    if (before['kind'] != 'search' or after['kind'] != 'search' or before['job_id'] != after['job_id']
            or before['case_baselines'] != after['case_baselines']):
        raise ValueError('real_jd_search_baseline_mismatch')
    comparison = {key: {'before': before[key], 'after': after[key]}
                  for key in ('duplicate_query_requests', 'search_requests', 'post_reads')}
    summary = {
        'version': manifest['version'], 'split': manifest['split'], 'mode': 'offline_archive_replay',
        'jobs': len({run['job_id'] for run in cases}), 'historical_runs': len(cases),
        'historical_attempts': sum(len(run['attempts']) for run in cases),
        'historical_model_http': sum(run['model_http'] for run in cases),
        'historical_model_accounted_upper_nano': sum(run['model_accounted_upper_nano'] for run in cases),
        'historical_usage_known': all(run['usage_known'] for run in cases),
        'reviewed_questions': sum(len((run['semantic_review'] or {}).get('rows', [])) for run in cases),
        'human_domain_reviewed_questions': 0,
        'model_http_this_replay': 0, 'search_http_this_replay': 0,
    }
    return {'summary': summary, 'cases': cases, 'search_comparison': comparison}


def markdown(report):
    s = report['summary']
    amount = Decimal(s['historical_model_accounted_upper_nano']) / 1_000_000_000
    lines = [
        '# 真实 JD 开发集基线', '',
        f"归档复算覆盖 {s['jobs']} 份招聘 JD、{s['historical_runs']} 次实网实验、"
        f"{s['historical_attempts']} 个组内场次。复算未访问模型或搜索服务。", '',
        '| 运行 | 实际场次 | 首题方式与来源 | 答后动作 | 搜索／回读 |', '| --- | ---: | --- | --- | --- |',
    ]
    for case in report['cases']:
        sources = Counter(f"{'脚本固定' if x['opening_mode'] == 'fixed_scripted' else '实模选题'} · "
                          f"{x['opening_source']}" for x in case['attempts'])
        after = Counter(x['after_answer'] for x in case['attempts'] if x['after_answer'])
        source_text = '、'.join(f'{key} × {value}' for key, value in sorted(sources.items()))
        after_text = '、'.join(f'{key} × {value}' for key, value in sorted(after.items())) or '未测'
        lines.append(f"| {case['id']} | {len(case['attempts'])} | {source_text} | {after_text} | "
                     f"{case['search_requests']}／{case['post_reads']} |")
    lines.extend(['', '## 同一 JD 的查询复验', '', '| 指标 | 修复前 | 修复后 |', '| --- | ---: | ---: |'])
    labels = {'duplicate_query_requests': '暖缓存重复查询', 'search_requests': '搜索总数', 'post_reads': '回读总数'}
    for key, values in report['search_comparison'].items():
        lines.append(f"| {labels[key]} | {values['before']} | {values['after']} |")
    lines.extend(['', '## 匿名初评', '',
                  '| 运行 | 样本 | 组别 | 第几题 | 相关性 | 深度 | 前提 | 承接 |',
                  '| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |'])
    for case in report['cases']:
        for item in (case['semantic_review'] or {}).get('rows', []):
            scores = [item['scores'][key] for key in DIMENSIONS]
            score_text = ' | '.join('未评' if score is None else str(score) for score in scores)
            lines.append(f"| {case['id']} | {item['case']} | {item['arm']} | {item['question']} | {score_text} |")
    lines.extend([
        '', f"历史模型 HTTP 共 {s['historical_model_http']} 次，账本估算 ¥{amount:.8f}，不含搜索费用。",
        f"保留 {s['reviewed_questions']} 条执行者匿名初评，真人领域复核为 {s['human_domain_reviewed_questions']} 条。",
        '逐组正文送达、题源、引文关联和评分见同目录 JSON。未测字段保留空值。', '',
    ])
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('validate', 'report'))
    parser.add_argument('--suite', type=Path, required=True)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--replace', metavar='RUN_ID=DIR', help='include one new live receipt without prior review scores')
    args = parser.parse_args(argv)
    private = Path.cwd() / '.private'
    suite = private_path(private, args.suite.resolve())
    if (args.command == 'report') != (args.out is not None):
        parser.error('report_requires_out_and_validate_has_no_output_directory')
    manifest = json.loads(suite.read_bytes())
    if args.replace:
        manifest = with_replacement(private, manifest, args.replace)
    report = evaluate(private, manifest)
    if args.out is not None:
        out = private_path(private, args.out.resolve())
        out.mkdir(parents=True, exist_ok=False)
        write(out / 'report.json', report)
        write(out / 'provenance.json', {'suite_sha256': sha(suite), 'analyzer_sha256': sha(__file__),
                                       'replacement': args.replace})
        (out / 'report.md').write_text(markdown(report), encoding='utf-8')
    print(json.dumps(report['summary'], ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
