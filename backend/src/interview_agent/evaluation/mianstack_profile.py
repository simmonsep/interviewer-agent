"""Deterministic aggregation of annotation records into a versioned style profile (node 2).

The same reviewed JSONL always yields the same statistics and the same profile
hash. Deduplication follows the plan's order - original post, then session, then
preview vs complete - and anything ambiguous is listed separately instead of
being counted in the trusted denominator. Frequencies describe this sample only;
they are never a claim about a company's next questions.

The profile carries no source text, resume, answer or login state.
"""
import json
from collections import Counter, defaultdict
from hashlib import sha256
from statistics import median

from interview_agent.evaluation.mianstack_schema import SCHEMA_VERSION, validate

COMMON, OPTIONAL, INSUFFICIENT = 'common', 'optional', 'insufficient'

# Original "main question -> next step" templates. Each states the answer cue it needs
# and when it applies; none carries source text.
TEMPLATES = (
    {'id': 'impl-failure-verify', 'from_style': 'implementation',
     'next_styles': ['failure_boundary', 'verification'],
     'requires_answer_cue': '原答提到具体实现或调用链',
     'applies_when': '主问为实现细节，且原答没有失败边界或验证'},
    {'id': 'compare-constraint-tradeoff', 'from_style': 'solution_compare',
     'next_styles': ['failure_boundary', 'extension_performance'],
     'requires_answer_cue': '原答比较了两个方案',
     'applies_when': '方案比较后，用约束变化逼出取舍'},
    {'id': 'troubleshoot-evidence', 'from_style': 'troubleshooting',
     'next_styles': ['verification'],
     'requires_answer_cue': '原答给出排查步骤或日志证据',
     'applies_when': '排查类回答需要落到可核对的验证'},
)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def deduplicate(records):
    """Keep one record per session (complete over preview); list ambiguous ones apart."""
    by_post = defaultdict(list)
    for record in records:
        by_post[record.source.dedup_id].append(record)
    kept, notes, ambiguous = [], [], []
    for dedup_id, group in sorted(by_post.items()):
        by_round = defaultdict(list)
        for record in group:
            by_round[record.session.round or ''].append(record)
        for round_name, items in sorted(by_round.items()):
            complete = [item for item in items if item.session.completeness == 'full']
            if complete:
                kept.append(complete[0])
                notes.append({'dedup_id': dedup_id, 'round': round_name,
                              'chosen': complete[0].session_id,
                              'reason': 'complete_over_preview' if len(items) > 1 else 'single'})
            elif len({item.session_id for item in items}) == 1:
                kept.append(items[0])
                notes.append({'dedup_id': dedup_id, 'round': round_name,
                              'chosen': items[0].session_id, 'reason': 'only_preview'})
            else:
                # Same post, same round, different session ids and no complete copy:
                # the session marker is ambiguous, so it is not trusted.
                ambiguous.extend(items)
    return kept, notes, ambiguous


def _session_style_sets(records):
    return [{turn.question_style.primary for turn in record.turns} for record in records]


def _turn_share(record):
    relations = Counter(turn.turn_relation.relation for turn in record.turns)
    total = sum(relations.values())
    return {'main': relations['main'] / total, 'followup': relations['followup'] / total}


def _chain(records):
    transitions = Counter()
    for record in records:
        ordered = sorted(record.turns, key=lambda turn: turn.turn)
        for previous, current in zip(ordered, ordered[1:]):
            relations = (previous.turn_relation.relation, current.turn_relation.relation)
            if relations == ('main', 'followup'):
                transitions['main_to_followup'] += 1
            elif relations[1] in ('topic_switch', 'main') and relations[0] == 'followup':
                transitions['followup_to_switch'] += 1
    return dict(transitions)


def _weight(rate):
    if rate >= 0.5:
        return COMMON
    if rate >= 0.2:
        return OPTIONAL
    return INSUFFICIENT


def aggregate(records, *, focus=('ai-application', '', 'intern')):
    """Statistics and a versioned profile from validated records."""
    typed = [validate(record) for record in records]
    kept, notes, ambiguous = deduplicate(typed)
    groups = defaultdict(list)
    for record in kept:
        groups[(record.session.job, record.session.round,
                record.session.recruitment_type)].append(record)

    stats, profile_groups = {}, {}
    for key, items in sorted(groups.items()):
        name = '|'.join(part or '-' for part in key)
        complete = [item for item in items
                    if item.session.completeness == 'full' and item.session.question_order == 'confirmed']
        entry = {'sessions': len(items), 'complete_sessions': len(complete),
                 'partial_observed': len(items) - len(complete),
                 'sample_completeness': ('full' if len(complete) == len(items)
                                         else 'partial' if complete else 'unknown')}
        if not complete:
            # Never estimate a frequency from missing content.
            entry.update(style_rate=None, soft_weight=None, turn_share=None, chain=None)
            profile_groups[name] = {'enabled': False, 'reason': 'no_complete_session'}
        else:
            style_sets = _session_style_sets(complete)
            counts = Counter(style for styles in style_sets for style in styles)
            entry['style_rate'] = {style: {'sessions_with_style': count, 'sessions': len(complete)}
                                   for style, count in sorted(counts.items())}
            entry['soft_weight'] = {style: _weight(count / len(complete))
                                    for style, count in sorted(counts.items())}
            shares = [_turn_share(item) for item in complete]
            entry['turn_share'] = {
                part: {'median': round(median(value[part] for value in shares), 3),
                       'range': [round(min(value[part] for value in shares), 3),
                                 round(max(value[part] for value in shares), 3)]}
                for part in ('main', 'followup')}
            entry['chain'] = _chain(complete)
            profile_groups[name] = {'enabled': True, 'soft_weight': entry['soft_weight'],
                                    'templates': [tpl['id'] for tpl in TEMPLATES
                                                  if tpl['from_style'] in counts]}
        stats[name] = entry

    sample_ids = sorted(f'{record.session_id}:{record.source.entry_id}' for record in kept)
    version = sha256(canonical({'schema': SCHEMA_VERSION, 'samples': sample_ids}).encode()).hexdigest()[:12]
    profile = {'schema': SCHEMA_VERSION, 'version': version, 'revision': len(kept),
               'focus_group': '|'.join(part or '-' for part in focus),
               'enabled': bool(profile_groups.get('|'.join(part or '-' for part in focus), {}).get('enabled')),
               'groups': profile_groups, 'templates': list(TEMPLATES)}
    return {'stats': stats, 'profile': profile,
            'dedup_notes': notes, 'ambiguous': [record.session_id for record in ambiguous]}
