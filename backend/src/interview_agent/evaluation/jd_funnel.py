"""Replay captured real-JD retrieval and interview stages without network or database access."""

import argparse
import csv
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from .__main__ import write
from .real_jd import archived_json, citation_counts, private_path


STAGES = ('retrieved', 'planner_seen', 'frozen', 'displayed', 'read', 'asked')


def fraction(numerator, denominator):
    return {'numerator': numerator, 'denominator': denominator,
            'value': numerator / denominator if denominator else None}


def assess(case, receipt, *, k=5):
    """Score relevance against the fixed corpus and coverage against annotated questions."""
    labels = case['labels']
    expected = {identity for identity, label in labels.items() if label['kind'] == 'relevant'}
    core = set(case['core'])
    stage_ids = {}
    for name in STAGES:
        values = receipt['stages'].get(name)
        if values is None:
            stage_ids[name] = None
            continue
        if not set(values) <= labels.keys():
            raise ValueError(f'jd_funnel_candidate_outside_corpus:{name}')
        stage_ids[name] = list(dict.fromkeys(values))

    session = receipt['session']
    events = session['events']
    if len({event['id'] for event in events}) != len(events):
        raise ValueError('jd_funnel_duplicate_event')
    questions = [event for event in events if event['kind'] == 'question']
    if any(event.get('session_id', session['id']) != session['id'] for event in events):
        raise ValueError('jd_funnel_cross_session_event')
    asked_ids = list(dict.fromkeys(receipt['topic_to_item'][event['payload']['topic_id']]
                                    for event in questions
                                    if event['payload']['topic_id'] in receipt['topic_to_item']))
    if stage_ids['asked'] != asked_ids or not set(asked_ids) <= set(stage_ids['frozen'] or ()):
        raise ValueError('jd_funnel_asked_trace_mismatch')
    citations = citation_counts(events, session.get('report'))
    substantive = [event['payload'] for event in questions
                   if event['payload'].get('kind') != 'familiarity']
    question_texts = [question['text'] for question in substantive]
    normalized = {''.join(ch for ch in text.casefold() if ch.isalnum()) for text in question_texts}
    assessed = {item for text in question_texts for item in case['question_coverage'].get(text, ())}
    retrieved = stage_ids['retrieved']
    first_k = set(retrieved[:k]) if retrieved is not None else None

    gaps = {}
    for identity in sorted(expected):
        if retrieved is None:
            gaps[identity] = 'retrieval_unobserved'
        elif identity not in retrieved:
            gaps[identity] = 'asked_outside_retrieval' if identity in asked_ids else 'not_retrieved'
        elif identity not in (stage_ids['frozen'] or ()):
            gaps[identity] = 'not_frozen'
        elif identity in asked_ids:
            gaps[identity] = 'asked'
        elif stage_ids['read'] is None:
            gaps[identity] = 'detail_read_unobserved'
        elif identity in stage_ids['read']:
            gaps[identity] = 'read_not_asked'
        else:
            gaps[identity] = 'not_read'

    return {
        'case': case['id'], 'mode': receipt['mode'], 'source_url': case['source_url'],
        'stages': stage_ids, 'stages_hit': {name: None if values is None else fraction(len(expected.intersection(values)), len(expected))
                                          for name, values in stage_ids.items()},
        'recall_at_k': None if first_k is None else fraction(len(first_k & expected), len(expected)),
        'core_coverage': fraction(len(assessed & core), len(core)),
        'unmapped_actual_questions': sum(text not in case['question_coverage'] for text in question_texts),
        'fixed_corpus_asked': fraction(len(expected.intersection(asked_ids)), len(asked_ids)),
        'no_relevant_candidate_fallback': None if expected else bool(questions and not asked_ids),
        'duplicate_question_texts': len(substantive) - len(normalized),
        'citations_by_origin': citations,
        'asked_by_source': dict(Counter(q.get('source') for q in substantive)),
        'gaps': gaps,
    }


def evaluate(root, suite):
    cases = archived_json(root, suite['manifest'])['cases']
    receipts = archived_json(root, suite['receipts'])['runs']
    indexed = {case['id']: case for case in cases}
    identities = {(receipt['case'], receipt['mode']) for receipt in receipts}
    if len(indexed) != len(cases) or len(identities) != len(receipts) or {key for key, _ in identities} != indexed.keys():
        raise ValueError('jd_funnel_case_set_mismatch')
    if any(not case['jd'] or any(row['quote'] not in case['jd'] for row in case['requirements']) for case in cases):
        raise ValueError('jd_funnel_missing_jd_anchor')
    if any(receipt['jd_sha256'] != sha256(indexed[receipt['case']]['jd'].encode()).hexdigest() for receipt in receipts):
        raise ValueError('jd_funnel_input_mismatch')
    k = suite.get('k', 5)
    if type(k) is not int or k <= 0:
        raise ValueError('jd_funnel_invalid_k')
    for key in indexed:
        if not {(key, 'general'), (key, 'preferred')} <= identities:
            raise ValueError('jd_funnel_missing_comparison_arm')
    return {'measurement': 'scripted_capture_replay', 'k': k, 'cases': len(cases),
            'runs': [assess(indexed[receipt['case']], receipt, k=k) for receipt in receipts]}, indexed, receipts


def export_blind_review(out, cases, receipts):
    rows = []
    for receipt in receipts:
        previous_question = previous_answer = ''
        number = 0
        for event in receipt['session']['events']:
            if event['kind'] == 'answer':
                previous_answer = event['payload']['text']
            elif event['kind'] == 'question':
                number += 1
                text = event['payload']['text']
                rows.append((receipt['case'], receipt['mode'], number, text, previous_question, previous_answer))
                previous_question, previous_answer = text, ''
    rows.sort(key=lambda row: sha256(repr(row).encode()).hexdigest())
    key = {}
    with (out / 'blind-review.csv').open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.writer(stream)
        writer.writerow(['sample', 'jd', 'previous_question', 'previous_answer', 'question',
                         'relevance', 'depth', 'premise', 'continuity', 'notes'])
        for index, (case, mode, number, text, previous, answer) in enumerate(rows, 1):
            identity = f'Q{index:02}'
            writer.writerow([identity, cases[case]['jd'], previous, answer, text, '', '', '', '', ''])
            key[identity] = {'case': case, 'mode': mode, 'question_index': number}
    write(out / 'review-key.json', key)


def markdown(report):
    def ratio(metric):
        if metric is None or metric['value'] is None:
            return '—'
        return f"{metric['numerator']}/{metric['denominator']}"

    k = report['k']
    lines = ['# Real-JD scripted baseline', '',
             f"{report['cases']} original JD excerpts, {len(report['runs'])} scripted sessions. "
             'Recall is measured on the annotated fixed corpus. A dash indicates missing evidence or a zero denominator.', '',
             f'| JD | Mode | Recall@{k} | Planner relevance | Asked relevance | Core coverage | Fallback |',
             '| --- | --- | --- | --- | --- | --- | --- |']
    for row in report['runs']:
        fallback = row['no_relevant_candidate_fallback']
        fallback_status = '—' if fallback is None else ('yes' if fallback else 'no')
        lines.append(f"| {row['case']} | {row['mode']} | {ratio(row['recall_at_k'])} | "
                     f"{ratio(row['stages_hit']['planner_seen'])} | {ratio(row['stages_hit']['asked'])} | "
                     f"{ratio(row['core_coverage'])} | {fallback_status} |")
    lines.extend(['', 'See report.json for stage IDs, misses and citation counts.', ''])
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    root = Path.cwd() / '.private'
    suite = private_path(root, args.suite.resolve())
    out = private_path(root, args.out.resolve())
    report, cases, receipts = evaluate(root, json.loads(suite.read_bytes()))
    out.mkdir(parents=True, exist_ok=False)
    write(out / 'report.json', report)
    (out / 'report.md').write_text(markdown(report), encoding='utf-8')
    export_blind_review(out, cases, receipts)
    print(json.dumps({'cases': report['cases'], 'runs': len(report['runs']), 'out': str(out)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
