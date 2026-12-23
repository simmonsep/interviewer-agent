"""新增业务 1 · A3: deterministic retrieval ordering inside an already-frozen bank.

The rules are deliberately boring, because the alternative (a semantic model) costs money and
cannot be reviewed line by line:

1. filter: role, enabled bank, already-asked item ids, and items whose kind is not askable;
2. rank: lexical overlap of the JD / training direction / current topic with the item's title,
   tags, question and (never shown to the candidate) reference;
3. stable tie-break: the bank's own order, so equal scores never shuffle between runs.

No model call, no network, no mutation of the item. A miss simply leaves the caller with no new
candidate; the caller must not widen the scope on its own.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Iterable

# Chinese text has no spaces, so a keyword is "a run of ASCII terms or a CJK bigram".
_ASCII = re.compile(r'[a-zA-Z][a-zA-Z0-9+#._-]*')
CONCEPTS_FILE = Path(__file__).with_name('concepts.json')
# Optional user overlay: the same {"concepts": {name: [regex, ...]}} shape.
CONCEPTS_PATH_ENV = 'INTERVIEW_AGENT_CONCEPTS_PATH'


def _read_concepts(path):
    try:
        document = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    raw = document.get('concepts') if isinstance(document, dict) else None
    if not isinstance(raw, dict):
        return {}
    result = {}
    for name, groups in raw.items():
        if not isinstance(name, str) or not name.strip():
            continue
        if isinstance(groups, str):
            groups = [groups]
        if not isinstance(groups, list):
            continue
        kept = tuple(group for group in groups if isinstance(group, str) and group.strip())
        if kept:
            result[name.strip()] = kept
    return result


def load_concepts(path=None):
    """The built-in catalog plus an optional overlay; bad files never raise."""
    concepts = _read_concepts(CONCEPTS_FILE)
    overlay = path or os.environ.get(CONCEPTS_PATH_ENV, '')
    if overlay:
        for name, groups in _read_concepts(overlay).items():
            concepts[name] = (*concepts.get(name, ()), *groups)
    return concepts


def _compile(concepts):
    compiled = {}
    for concept, groups in concepts.items():
        patterns = []
        for group in groups:
            try:
                patterns.append(re.compile(group, re.I | re.ASCII))
            except re.error:
                continue  # one bad pattern must not take the main chain down
        if patterns:
            compiled[concept] = tuple(patterns)
    return compiled


# Groups describe teaching points that have multiple expressions across the JD and question bank.
# Each point requires every group to match. Broad words like "evaluation" and "memory" alone
# cannot connect a role to a question. The catalog lives in concepts.json (extensible).
_CONCEPTS = load_concepts()
_CONCEPT_MATCHERS = _compile(_CONCEPTS)


def reload_concepts(path=None):
    """Re-read the catalog (used by tests and after a user edits the overlay)."""
    global _CONCEPTS, _CONCEPT_MATCHERS
    _CONCEPTS = load_concepts(path)
    _CONCEPT_MATCHERS = _compile(_CONCEPTS)
    return _CONCEPTS


def teaching_concepts(text: str) -> frozenset[str]:
    """Match a small versioned vocabulary of specific bilingual teaching points."""
    return frozenset(concept for concept, groups in _CONCEPT_MATCHERS.items()
                     if all(pattern.search(text) for pattern in groups))


# Short or already-canonical technical words are never stemmed.
_STEM_EXEMPT = frozenset({
    'redis', 'postgres', 'postgresql', 'kubernetes', 'k8s', 'css', 'aws', 'ios', 'nextjs',
    'pandas', 'keras', 'java', 'kafka', 'sql', 'http', 'grpc', 'oauth', 'jwt', 'nginx',
    'docker', 'linux', 'mysql', 'mongo', 'mongodb', 'graphql', 'webhook', 'async', 'await',
    'class', 'pass', 'import', 'return', 'yield', 'lambda', 'tuple', 'list', 'dict', 'set',
})


def _stems(token: str) -> set[str]:
    """Minimal, dependency-free English inflection candidates (the original is kept)."""
    extra = set()
    if len(token) <= 4 or not token.isalpha() or token in _STEM_EXEMPT:
        return extra
    if token.endswith('ies') and len(token) > 5:
        extra.add(token[:-3] + 'y')
    elif token.endswith('es') and len(token) > 4:
        extra.add(token[:-1])
        if token[-3] in 'sxz' or token[-4:-2] in ('ch', 'sh'):
            extra.add(token[:-2])
    elif token.endswith('s') and not token.endswith(('ss', 'us', 'is')):
        extra.add(token[:-1])
    if token.endswith('ing') and len(token) > 6:
        stem = token[:-3]
        extra.update((stem, stem + 'e'))
    elif token.endswith('ed') and len(token) > 5:
        stem = token[:-2]
        extra.update((stem, stem + 'e'))
    return {value for value in extra if len(value) >= 3}


def keywords(text: str) -> set[str]:
    lowered = (text or '').lower()
    terms = {token for token in _ASCII.findall(lowered) if len(token) >= 2}
    terms.update(stem for token in tuple(terms) for stem in _stems(token))
    cjk = [ch for ch in lowered if '\u4e00' <= ch <= '\u9fff']
    terms.update(''.join(cjk[index:index + 2]) for index in range(len(cjk) - 1))
    return terms


def suggested_tags(title, question, tags=()) -> list[str]:
    """Append deterministic concept/technical tags; the author's tags come first, unchanged."""
    existing = [str(tag).strip() for tag in tags or () if str(tag).strip()]
    known = set(existing)
    text = f'{title or ""} {question or ""}'
    additions = []
    for concept in sorted(teaching_concepts(text)):
        if concept not in known:
            additions.append(concept)
            known.add(concept)
    for term in sorted(keywords(text) - GENERIC):
        if len(term) >= 3 and term.isascii() and term.isalpha() and term not in known:
            additions.append(term)
            known.add(term)
    return [tag[:30] for tag in [*existing, *additions]][:8]


def score(item: dict[str, Any], query: set[str], current_topic: str | None) -> int:
    """Higher is more relevant. Tags count double: they are the author's own labels."""
    if not query:
        return 0
    haystack = ' '.join(str(item.get(key) or '') for key in ('title', 'question', 'reference'))
    # Generic JD words (熟悉/了解/负责/经验...) must not create overlap on their own.
    value = len(query & (keywords(haystack) - GENERIC))
    value += 2 * len(query & (keywords(' '.join(item.get('tags') or [])) - GENERIC))
    if current_topic and current_topic in (item.get('topic_ids') or []):
        value += 3
    return value


def rank(items: Iterable[dict[str, Any]], *, jd_text: str = '', direction: str = '',
         current_topic: str | None = None, asked: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Filter then order. Items keep their original fields; nothing is rewritten."""
    asked_ids = {str(item) for item in asked}
    query = keywords(jd_text) | keywords(direction)
    kept = [item for item in items
            if str(item.get('item_id')) not in asked_ids
            and item.get('kind', 'knowledge') in ('knowledge', 'short_answer')
            and (item.get('roles') is None or item.get('roles'))]
    ordered = sorted(enumerate(kept),
                     key=lambda pair: (-score(pair[1], query, current_topic), pair[0]))
    return [item for _, item in ordered]


def suggest_topics(topics: dict[str, dict], *, jd_text: str = '', direction: str = '',
                   limit: int = 5) -> list[dict[str, str]]:
    """Rank frozen topics for the model view.

    Only ids and titles are returned: the model can then `read_topics` the ones it wants. Sending
    the whole pack (references included) would blow the payload budget.
    """
    query = keywords(jd_text) | keywords(direction)
    scored = []
    for order, (topic_id, item) in enumerate((topics or {}).items()):
        score = score_topic(item, query)
        scored.append((score, order, topic_id, item))
    scored.sort(key=lambda row: (-row[0], row[1]))
    picked = [row for row in scored if row[0] > 0][:limit] or scored[:limit]
    return [{'id': topic_id, 'title': str(item.get('title') or topic_id)} for _, _, topic_id, item in picked]


def score_topic(item: dict, query: set[str]) -> int:
    if not query:
        return 0
    haystack = ' '.join(str(item.get(key) or '') for key in ('title', 'base', 'reference'))
    return (len(query & (keywords(haystack) - GENERIC))
            + 2 * len(query & (keywords(' '.join(item.get('tags') or [])) - GENERIC)))


# Bigrams that appear in almost every JD and say nothing about the teaching point.
GENERIC = frozenset({
    '熟悉', '了解', '掌握', '应用', '实习', '开发', '设计', '优化', '实现', '问题', '什么',
    '怎样', '如何', '可以', '需要', '说明', '验证', '定位', '方案', '使用', '进行', '相关',
    '工作', '经验', '能力', '要求', '负责', '参与', '一个', '我们', '自己', '以及', '或者',
})


def preferred_private_ids(topics: dict[str, dict], *, jd_text: str = '', direction: str = '',
                          limit: int = 5) -> list[str]:
    """Private-bank topic ids that match this JD/direction, best first.

    Source is read from `bank_item.origin` (a selected built-in bank can also produce `b-` ids).
    Only the *teaching point* counts - title and base question, minus generic bigrams. A shared
    word in the reference, the URL or a coarse tag is not enough: live rag16 asked a cache-hit-rate
    question for a locks/idempotency JD because both mention Redis (and even an explicit
    "fall back when the point differs" line did not change the choice). No positive match means no
    candidate, which keeps the role pack in play instead of pushing an off-topic bank item.
    """
    query = keywords(jd_text) | keywords(direction)
    if not query:
        return []
    matched = []
    for order, (topic_id, item) in enumerate((topics or {}).items()):
        origin = str((item.get('bank_item') or {}).get('origin') or '')
        if origin != 'private':
            continue
        teaching = f"{item.get('title') or ''} {item.get('base') or ''}"
        score = len(query & (keywords(teaching) - GENERIC))
        if score > 0:
            matched.append((score, order, topic_id))
    matched.sort(key=lambda row: (-row[0], row[1]))
    return [topic_id for _, _, topic_id in matched[:limit]]


def opening_private_ids(scope, topics=None):
    context = scope.get('training_context') or {}
    if topics is None:
        topics = scope['pack']['topics']
    jd = context.get('jd_text', '')
    preferred = preferred_private_ids(topics, jd_text=jd, direction=context.get('direction', ''))
    if not preferred:
        preferred = [identity for identity, topic in topics.items() if topic.get('saved_experience')][:5]
    if scope.get('experience_selection') and not preferred and not jd:
        # When there is no JD, selecting a specific source is itself the opening preference.
        return [identity for identity, topic in topics.items() if topic.get('imported_experience')][:5]
    return preferred
