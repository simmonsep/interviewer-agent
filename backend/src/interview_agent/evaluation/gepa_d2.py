"""D2: blind three-arm comparison on the frozen real-JD suite.

Arms: production V2, human V3, and the B-node GEPA candidate. The holdout rows are
evaluated only after the arms are fixed; nothing is tuned on holdout. Every model
call goes through the same DB-backed reservation/settlement ledger as D1.
"""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
import random
import sys
import time
from pathlib import Path
from uuid import uuid4

from interview_agent.api.__main__ import selector_loop
from interview_agent.billing.config import default_policy
from interview_agent.billing.ledger import authorize
from interview_agent.desktop import key_vault
from interview_agent.interviews.billing import InterviewPolicy
from interview_agent.interviews.followup_prompts import INSTRUCTIONS
from interview_agent.interviews.followups import ADAPTIVE_VERSION, EXPERIMENTAL_ADAPTIVE_VERSION

from .followup_prompt import load
from .gepa_live import APP, OWNER, EvaluationLedger, LiveFollowupAdapter

SPLITS = ('development', 'validation', 'holdout')
DEFAULT_CANDIDATE = Path('.private/gepa-c/candidate.json')


def arms(candidate_path):
    candidate = json.loads(candidate_path.read_text(encoding='utf-8'))
    return [
        {'name': 'V2', 'instruction': INSTRUCTIONS[ADAPTIVE_VERSION],
         'sha256': sha256(INSTRUCTIONS[ADAPTIVE_VERSION].encode()).hexdigest()},
        {'name': 'V3', 'instruction': INSTRUCTIONS[EXPERIMENTAL_ADAPTIVE_VERSION],
         'sha256': sha256(INSTRUCTIONS[EXPERIMENTAL_ADAPTIVE_VERSION].encode()).hexdigest()},
        {'name': 'GEPA-B', 'instruction': candidate['text'],
         'sha256': sha256(candidate['text'].encode()).hexdigest()},
    ]


def _question_text(row):
    reason = row.get('reason') or ''
    if reason.startswith('error:'):
        return f'（未产出题目：{reason}）'
    question = row.get('result', {}).get('question') or {}
    return question.get('text') or '结束'


def _hard(row):
    question = row.get('result', {}).get('question') or {}
    reason = row.get('reason') or ''
    return {
        'action': row.get('result', {}).get('action'),
        'source': question.get('source'),
        'adaptive_used': question.get('source') == 'answer_followup',
        'score': row.get('score'),
        'reason': reason,
        'hard_error': reason.startswith('error:'),
    }


def _blind_markdown(review):
    lines = ['# D2 三臂盲评表', '',
             'X/Y/Z 的臂别在 `review-key.json` 中，评分前不要打开。',
             '每项 0–2 分：岗位相关、承接原答、增加诊断信息、无虚构；先登记硬条件失败。', '']
    for row in review:
        lines += [f"## {row['id']}", '',
                  f"**JD**：{row['jd']}", '',
                  f"**原问**：{row['previous_question']}", '',
                  f"**原答**：{row['answer']}", '',
                  f"- X：{row['X']}", f"- Y：{row['Y']}", f"- Z：{row['Z']}", '',
                  '硬条件失败（若有）：', '',
                  '| 项 | X | Y | Z | 依据 |', '| --- | --- | --- | --- | --- |',
                  '| 岗位相关 |  |  |  |  |',
                  '| 承接原答 |  |  |  |  |',
                  '| 增加诊断信息 |  |  |  |  |',
                  '| 无虚构 |  |  |  |  |',
                  '| 硬条件失败 |  |  |  |  |', '']
        lines += ['---', '']
    return '\n'.join(lines)


async def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--candidate', type=Path, default=DEFAULT_CANDIDATE)
    parser.add_argument('--authorization', default=None)
    parser.add_argument('--max-http', type=int, default=96)
    parser.add_argument('--max-nano', type=int, default=2_000_000_000)
    parser.add_argument('--repeats', type=int, default=2)
    parser.add_argument('--split', choices=SPLITS, action='append')
    parser.add_argument('--seed', type=int, default=0)
    parser.add_argument('--execute-live', action='store_true')
    args = parser.parse_args(argv)

    manifest, cases, oracles = load(args.suite)
    selected = args.split or list(SPLITS)
    chosen = [case for case in cases if case['split'] in selected]
    plan = {'suite': manifest, 'splits': selected, 'cases': [case['id'] for case in chosen],
            'repeats': args.repeats, 'arms': [arm['name'] for arm in arms(args.candidate)],
            'decisions': len(chosen) * args.repeats * 3,
            'max_http': args.max_http, 'max_nano': args.max_nano}
    if not args.execute_live:
        print(json.dumps({'status': 'preflight_only', **plan}, ensure_ascii=False))
        return 0

    key = key_vault.load()
    if not key:
        raise SystemExit('model_credentials_unavailable')
    policy = InterviewPolicy.model_validate(default_policy().model_dump() | {'max_payload_bytes': 65536})
    authorization = args.authorization or f'gepa-d2-{uuid4().hex[:12]}'
    await authorize(OWNER, policy, authorization, args.max_nano)
    ledger = EvaluationLedger(policy, authorization, APP.conninfo(), args.max_http)
    adapter = LiveFollowupAdapter(cases, oracles, ledger, key)
    arm_rows = arms(args.candidate)
    args.out.mkdir(parents=True, exist_ok=False)

    review, review_key, private = [], {}, []
    try:
        for case in chosen:
            for repeat in range(args.repeats):
                round_rows = []
                for arm in arm_rows:
                    before = ledger.http_attempts
                    started = time.monotonic()
                    row = await adapter._one(case['id'], arm['instruction'])
                    round_rows.append({'arm': arm['name'], 'sha256': arm['sha256'], 'row': row,
                                       'http': ledger.http_attempts - before,
                                       'seconds': round(time.monotonic() - started, 3)})
                labels = ['X', 'Y', 'Z']
                random.Random(f'{args.seed}:{case["id"]}:{repeat}').shuffle(round_rows)
                alias = f'Q{len(review) + 1:02}'
                row = {'id': alias, 'jd': case['jd'], 'previous_question': case['question'],
                       'answer': case['answer']}
                mapping = {'case_id': case['id'], 'split': case['split'], 'repeat': repeat + 1}
                for label, item in zip(labels, round_rows):
                    row[label] = _question_text(item['row'])
                    mapping[label] = item['arm']
                    mapping[label + '_sha256'] = item['sha256']
                    mapping[label + '_hard'] = _hard(item['row'])
                    mapping[label + '_http'] = item['http']
                    mapping[label + '_seconds'] = item['seconds']
                review.append(row)
                review_key[alias] = mapping
                private.append({'id': alias, 'case_id': case['id'], 'split': case['split'],
                                'repeat': repeat + 1, 'rows': round_rows})
        status = 'completed'
    except Exception as error:
        status = 'stopped'
        error_text = f'{type(error).__name__}:{error}'
        print(f'stopped: {error_text}', file=sys.stderr)
    finally:
        summary = await ledger.summary()
        hard = {}
        for alias, mapping in review_key.items():
            for label in ('X', 'Y', 'Z'):
                arm = mapping[label]
                hard.setdefault(arm, {'questions': 0, 'adaptive_used': 0, 'errors': 0,
                                      'finish': 0, 'ask_question': 0, 'http': 0})
                hard[arm]['questions'] += 1
                hard[arm]['adaptive_used'] += int(mapping[label + '_hard']['adaptive_used'])
                hard[arm]['errors'] += int(mapping[label + '_hard']['hard_error'])
                hard[arm]['finish'] += int(mapping[label + '_hard']['action'] == 'finish')
                hard[arm]['ask_question'] += int(mapping[label + '_hard']['action'] == 'ask_question')
                hard[arm]['http'] += mapping[label + '_http']
        report = {'status': status, 'authorization': authorization, 'suite': manifest,
                  'plan': plan, 'arms': [{'name': arm['name'], 'sha256': arm['sha256']}
                                         for arm in arm_rows],
                  'hard_conditions': hard, 'ledger': summary,
                  'provider_http': summary['http_attempts'],
                  'cost_nano': summary['accounted_upper_nano'],
                  'review_key_sha256': sha256(
                      json.dumps(review_key, ensure_ascii=False, sort_keys=True, default=str)
                      .encode()).hexdigest(),
                  'private_sha256': sha256(
                      json.dumps(private, ensure_ascii=False, sort_keys=True, default=str)
                      .encode()).hexdigest()}
        if status == 'stopped':
            report['error'] = error_text
        (args.out / 'report.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
        (args.out / 'private-results.json').write_text(
            json.dumps(private, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
        (args.out / 'blind-review.json').write_text(
            json.dumps(review, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
        (args.out / 'review-key.json').write_text(
            json.dumps(review_key, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
        (args.out / 'blind-review.md').write_text(_blind_markdown(review), encoding='utf-8')
        print(json.dumps({'status': status, 'blind_rows': len(review),
                          'arm_decisions': len(review) * 3,
                          'http': summary['http_attempts'],
                          'cost_nano': summary['accounted_upper_nano'],
                          'hard_conditions': hard}, ensure_ascii=False))
    return 0 if status == 'completed' else 2


if __name__ == '__main__':
    sys.exit(asyncio.run(main(), loop_factory=selector_loop))
