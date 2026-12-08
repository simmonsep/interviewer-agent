"""Shadow benchmark for the frozen interview corpus. No production policy changes."""

import argparse
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from interview_agent.interviews.jd_coverage import requirements, selection_priority
from interview_agent.question_banks.ranking import keywords

from .real_jd import archived_json


ALIASES = {'go': 'golang', 'coroutines': 'coroutine', 'asynchronous': 'coroutine', 'asyncio': 'coroutine'}
EXACT_TITLE_TERMS = frozenset({'langgraph', 'golang'})
TOP_K = 5
DENSE_LIMIT = 3
RRF_OFFSET = 60


def alias_keywords(text):
    return {ALIASES.get(term, term) for term in keywords(text)}


def eligible(case):
    """Fixture projection mirrors the already-authorized frozen bank boundary."""
    return {item['item_id']: item for item in case['bank']
            if item.get('enabled', True) and item.get('version', 1) == item.get('active_version', 1)
            and item.get('owner', 'same') == 'same' and case['role'] in item.get('roles', [case['role']])}


def related_rows(case, items, *, aliases=False, concepts=False):
    topics = {identity: {'title': item['title'], 'base': item['question'], 'bank_item': {'origin': 'private'}}
              for identity, item in items.items()}
    options = {'keyword_fn': alias_keywords, 'exact_title_terms': EXACT_TITLE_TERMS} if aliases else {}
    return sorted(requirements(case['jd'], topics, match_concepts=concepts, **options), key=selection_priority)


def lexical(case, items, *, aliases=False):
    rows = related_rows(case, items, aliases=aliases)
    return list(dict.fromkeys(identity for row in rows for identity in row['candidates']))[:TOP_K]


def rrf(sparse, dense):
    scores = {}
    for ranks in (sparse, dense):
        for rank, identity in enumerate(dict.fromkeys(ranks), 1):
            scores[identity] = scores.get(identity, 0) + 1 / (RRF_OFFSET + rank)
    return sorted(scores, key=lambda identity: (-scores[identity], identity))[:TOP_K]


def embedding_input(cases):
    return {case['id']: {
        'queries': [row['quote'] for row in requirements(case['jd'], {}) if row.get('importance') != 'optional'],
        'passages': {identity: f"{item['title']}\n{item['question']}" for identity, item in eligible(case).items()},
    } for case in cases}


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def measure(cases, scores=None):
    captured = embedding_input(cases)
    if scores and scores['input_sha256'] != fingerprint(captured):
        raise ValueError('hybrid_embedding_input_mismatch')
    reports = []
    for case in cases:
        items = eligible(case)
        relevant = {item for item in items if case['labels'][item]['kind'] == 'relevant'}
        rankings = {'lexical': lexical(case, items), 'alias': lexical(case, items, aliases=True)}
        matched_rows = related_rows(case, items, concepts=True)
        rankings['concept'] = list(dict.fromkeys(identity for row in matched_rows
                                                 for identity in row['candidates']))[:TOP_K]
        similarity = None
        if scores:
            similarity = scores['scores'][case['id']]
            if similarity.keys() != items.keys() or not all(isfinite(value) for value in similarity.values()):
                raise ValueError('hybrid_embedding_scope_mismatch')
            dense = sorted(similarity, key=lambda key: (-similarity[key], key))[:DENSE_LIMIT]
            rankings['hybrid'] = rrf(rankings['alias'], dense)
            # Fuse only within the same JD requirement. A vector-only near neighbour cannot
            # enter the result, and a lower-priority requirement cannot displace a core one.
            qualified = []
            for row in matched_rows:
                sparse = list(row['candidates'])
                dense = sorted(sparse, key=lambda key: (-similarity[key], key))[:DENSE_LIMIT]
                qualified.extend(rrf(sparse, dense))
            rankings['qualified_hybrid'] = list(dict.fromkeys(qualified))[:TOP_K]
        runs = {}
        for mode, ranking in rankings.items():
            hit = len(relevant.intersection(ranking))
            runs[mode] = {'ranked': ranking, 'hit': hit, 'eligible_relevant': len(relevant),
                          'recall_at_5': hit / len(relevant) if relevant else None,
                          'non_relevant_returned': sum(identity not in relevant for identity in ranking),
                          'false_positive_no_match': bool(ranking) if not relevant else None,
                          'exact_first': ranking[:1] == [case['exact_item']] if 'exact_item' in case else None}
        reports.append({'id': case['id'], 'split': case.get('split', 'real_jd_development'),
                        'runs': runs, 'cosine': similarity})
    return {'cases': reports, 'suite_sha256': fingerprint(cases),
            'embedding_version': scores.get('model') if scores else None,
            'inference_seconds': scores.get('inference_seconds') if scores else None}


def read(path):
    return json.loads(path.read_bytes())


def load_cases(path):
    cases = read(path)['cases']
    for case in cases:
        if 'archive' in case:
            job = archived_json(path.parent, case['archive'])
            if str(job['id']) != case['job_id'] or job['absolute_url'] != case['source_url']:
                raise ValueError('hybrid_job_archive_mismatch')
    return cases


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('inputs', 'report'))
    parser.add_argument('--real-jd', type=Path, required=True)
    parser.add_argument('--diagnostics', type=Path)
    parser.add_argument('--scores', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    cases = load_cases(args.real_jd)
    if args.diagnostics:
        cases += load_cases(args.diagnostics)
    result = (embedding_input(cases) if args.operation == 'inputs'
              else measure(cases, read(args.scores) if args.scores else None))
    with args.out.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False)
        stream.write('\n')


if __name__ == '__main__':
    main()
