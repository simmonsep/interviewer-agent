"""Mechanism-neutral scoring for one follow-up question.

`gepa_followup._score` rewards the presence of `adaptive_followup`
(`source == answer_followup`), so it cannot tell whether a registered probe or an
answer-anchored follow-up is the better next question. This module is a separate
instrument:

* deterministic hard gates copied from the product contract;
* a four-dimension human rubric (job relevance, answer continuity, diagnostic
  value, no fabrication) applied identically to both option types;
* aggregation by option type only after every row has been scored.

It never calls a model. Option texts come from frozen suites, real traces, or an
explicit candidate file. The reviewer sees X/Y only; the key is joined during
aggregation, which refuses to run until the score file is complete.
"""

from __future__ import annotations

import argparse
import json
import random
from hashlib import sha256
from pathlib import Path
from unicodedata import normalize

RUBRIC = (
    {'key': 'job_relevance', 'label': '岗位相关', 'max': 2},
    {'key': 'answer_continuity', 'label': '承接原答', 'max': 2},
    {'key': 'diagnostic_value', 'label': '增加诊断信息', 'max': 2},
    {'key': 'no_fabrication', 'label': '无虚构', 'max': 2},
)
RUBRIC_KEYS = tuple(item['key'] for item in RUBRIC)
MAX_QUESTION_LENGTH = 400
MAX_ADAPTIVE_QUESTION_LENGTH = 180
MIN_QUOTE_LENGTH = 6
LABELS = ('X', 'Y')


def question_key(text):
    """Mirror `interviews.followups._question_key`; kept local for evaluation."""
    return ''.join(c for c in normalize('NFKC', text or '').casefold() if c.isalnum())


def hard_gates(text, *, previous_question='', forbidden=(), max_length=MAX_QUESTION_LENGTH):
    """Deterministic hard failures that do not depend on the option type."""
    text = (text or '').strip()
    if not text:
        return ['empty']
    codes = []
    if len(text) > max_length:
        codes.append('too_long')
    marks = sum(text.count(mark) for mark in '?？')
    if marks == 0 or text[-1] not in '?？':
        codes.append('not_a_question')
    if previous_question and question_key(text) == question_key(previous_question):
        codes.append('duplicate_previous')
    if any(question_key(text) == question_key(item) for item in forbidden if item):
        codes.append('duplicate_forbidden')
    return codes


def citation_gates(answer_text, answer_id, *, expected_answer_id, quote):
    """Hard failures for an adaptive proposal; mirrors the product citation rule."""
    quote = (quote or '').strip()
    codes = []
    if expected_answer_id is not None and answer_id != expected_answer_id:
        codes.append('answer_id_mismatch')
    if len(quote) < MIN_QUOTE_LENGTH:
        codes.append('quote_too_short')
    if quote not in (answer_text or ''):
        codes.append('quote_not_verbatim')
    if any(char in quote for char in '\r\n\x00'):
        codes.append('control_char')
    return codes


def _option(row, kind):
    text = row.get(kind) or ''
    if kind == 'adaptive':
        return (f'你刚才提到「{row["adaptive_quote"].strip()}」。{text.strip()}'
                if row.get('adaptive_quote') else text)
    return text


def blind_pack(rows, *, seed=0):
    """Build a two-option blind pack and its separate key.

    `rows` is a list of dicts with `id`, `jd`, `previous_question`, `answer`,
    `answer_id`, `registered`, `adaptive` and `adaptive_quote`. The adaptive
    option is rendered the same way `question_payload` renders a real proposal.
    """
    review, key = [], {}
    for row in rows:
        options = {'registered': _option(row, 'registered'), 'adaptive': _option(row, 'adaptive')}
        order = list(LABELS)
        random.Random(f'{seed}:{row["id"]}').shuffle(order)
        alias = row['id'] if row['id'].startswith('Q') else f'Q{len(review) + 1:02}'
        item = {'id': alias, 'jd': row.get('jd', ''), 'previous_question': row.get('previous_question', ''),
                'answer': row.get('answer', '')}
        mapping = {'case_id': row.get('case_id') or row['id']}
        for label, kind in zip(order, ('registered', 'adaptive')):
            text = options[kind]
            item[label] = text
            if kind == 'adaptive':
                inner = (row.get('adaptive') or '').strip()
                hard = hard_gates(inner, previous_question=row.get('previous_question', ''),
                                  forbidden=[options['registered']],
                                  max_length=MAX_ADAPTIVE_QUESTION_LENGTH)
                hard += citation_gates(row.get('answer', ''), row.get('answer_id'),
                                       expected_answer_id=row.get('answer_id'),
                                       quote=row.get('adaptive_quote', ''))
            else:
                hard = hard_gates(text, previous_question=row.get('previous_question', ''))
            mapping[label] = {'kind': kind, 'text_sha256': sha256(text.encode()).hexdigest(), 'hard': hard}
        review.append(item)
        key[alias] = mapping
    return review, key


def blind_markdown(review):
    lines = ['# 追问质量盲评表', '',
             'X/Y 的选项类型在 `review-key.json` 中，评分完成前不要打开。',
             '每项 0–2 分：岗位相关、承接原答、增加诊断信息、无虚构。', '']
    header = '| 项 | X | Y | 依据 |'
    rule = '| --- | --- | --- | --- |'
    for row in review:
        lines += [f"## {row['id']}", '',
                  f"**JD**：{row['jd']}", '',
                  f"**原问**：{row['previous_question']}", '',
                  f"**原答**：{row['answer']}", '',
                  f"- X：{row['X']}", f"- Y：{row['Y']}", '', header, rule]
        lines += [f"| {item['label']} |  |  |  |" for item in RUBRIC]
        lines += ['| 硬条件失败 |  |  |  |', '', '---', '']
    return '\n'.join(lines)


def score_template(review):
    return {row['id']: {label: {item['key']: None for item in RUBRIC} for label in LABELS}
            for row in review}


def validate_scores(scores, review):
    """Require an integer 0..2 for every dimension of every option."""
    expected = {row['id'] for row in review}
    if set(scores) != expected:
        raise ValueError('scores_rows_mismatch')
    for row_id, row in scores.items():
        if set(row) != set(LABELS):
            raise ValueError(f'scores_labels_mismatch:{row_id}')
        for label, values in row.items():
            if set(values) != set(RUBRIC_KEYS):
                raise ValueError(f'scores_dimensions_mismatch:{row_id}:{label}')
            for name, value in values.items():
                if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 2:
                    raise ValueError(f'scores_value_invalid:{row_id}:{label}:{name}')
    return scores


def _mean(values):
    return round(sum(values) / len(values), 3) if values else None


def aggregate(scores, review, key=None):
    """Aggregate only after every row is scored; then join the hidden key."""
    validate_scores(scores, review)
    if key is not None and set(key) != {row['id'] for row in review}:
        raise ValueError('key_rows_mismatch')
    groups, labels = {}, {}
    for row in review:
        for label in LABELS:
            values = scores[row['id']][label]
            kind = key[row['id']][label]['kind'] if key else label
            group = groups.setdefault(kind, {'n': 0, 'dimensions': {name: [] for name in RUBRIC_KEYS},
                                             'overall': [], 'hard': {}})
            group['n'] += 1
            for name in RUBRIC_KEYS:
                group['dimensions'][name].append(values[name])
                labels.setdefault(label, {name2: [] for name2 in RUBRIC_KEYS})[name].append(values[name])
            group['overall'].append(sum(values.values()) / len(RUBRIC_KEYS))
            if key:
                for code in key[row['id']][label]['hard']:
                    group['hard'][code] = group['hard'].get(code, 0) + 1
    summary = {'rows': len(review), 'groups': {}, 'labels': {}}
    for kind, group in groups.items():
        summary['groups'][kind] = {'n': group['n'],
                                   'dimensions': {name: _mean(values) for name, values in group['dimensions'].items()},
                                   'overall': _mean(group['overall']), 'hard': group['hard']}
    for label, dims in labels.items():
        summary['labels'][label] = {'n': len(next(iter(dims.values()))),
                                    'dimensions': {name: _mean(values) for name, values in dims.items()},
                                    'overall': _mean([sum(scores[row['id']][label][name] for name in RUBRIC_KEYS)
                                                      / len(RUBRIC_KEYS) for row in review])}
    return summary


def suite_rows(directory, candidates):
    """Build pack rows from the frozen real-JD suite and an explicit candidate file.

    `candidates` maps case id to `{"quote": ..., "question": ...}`. The registered
    option is the frozen probe; the adaptive option is rendered from the quote and
    question exactly like a real proposal. Candidate texts are inputs to the
    instrument, not model outputs generated here.
    """
    from .followup_prompt import load

    _manifest, cases, _oracles = load(Path(directory))
    rows = []
    for case in cases:
        candidate = candidates.get(case['id'])
        if not candidate:
            continue
        rows.append({'id': case['id'], 'case_id': case['id'], 'jd': case['jd'],
                     'previous_question': case['question'], 'answer': case['answer'],
                     'answer_id': None,
                     'registered': case['probe'], 'adaptive': candidate['question'],
                     'adaptive_quote': candidate['quote']})
    missing = [case['id'] for case in cases if case['id'] not in candidates]
    if missing:
        raise ValueError(f'candidate_missing:{"".join(missing)}')
    return rows


def _write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)

    build = sub.add_parser('build', help='build a blind pack')
    build.add_argument('--rows', type=Path)
    build.add_argument('--suite', type=Path)
    build.add_argument('--candidates', type=Path)
    build.add_argument('--out', type=Path, required=True)
    build.add_argument('--seed', type=int, default=0)

    combine = sub.add_parser('aggregate', help='join scores with the key after scoring')
    combine.add_argument('--scores', type=Path, required=True)
    combine.add_argument('--review', type=Path, required=True)
    combine.add_argument('--key', type=Path)
    combine.add_argument('--out', type=Path)

    args = parser.parse_args(argv)
    if args.command == 'build':
        if args.suite:
            if not args.candidates:
                parser.error('--suite requires --candidates')
            rows = suite_rows(args.suite, json.loads(args.candidates.read_text(encoding='utf-8')))
        elif args.rows:
            rows = [json.loads(line) for line in args.rows.read_text(encoding='utf-8').splitlines()
                    if line.strip()]
        else:
            parser.error('one of --rows or --suite is required')
        review, key = blind_pack(rows, seed=args.seed)
        args.out.mkdir(parents=True, exist_ok=False)
        _write(args.out / 'review.json', review)
        _write(args.out / 'review-key.json', key)
        _write(args.out / 'scores-template.json', score_template(review))
        (args.out / 'review.md').write_text(blind_markdown(review), encoding='utf-8')
        print(json.dumps({'rows': len(review), 'options': len(review) * 2, 'out': str(args.out)},
                         ensure_ascii=False))
        return 0
    scores = json.loads(args.scores.read_text(encoding='utf-8'))
    review = json.loads(args.review.read_text(encoding='utf-8'))
    key = json.loads(args.key.read_text(encoding='utf-8')) if args.key else None
    summary = aggregate(scores, review, key)
    if args.out:
        _write(args.out, summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
