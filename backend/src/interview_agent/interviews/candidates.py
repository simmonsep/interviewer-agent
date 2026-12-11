"""One deterministic order for sourced experience, private banks and generated questions.

The source of a question and the way its wording was formed are separate facts:
- `saved_experience` is an uploaded original/transcription with a frozen quote;
- `public_experience` is a connector-verified public citation;
- `wiki` is an approved Wiki topic (it inherits its evidence);
- `private_bank` is a user-confirmed bank item;
- `jd_generated` is a model-authored question with no verified source;
- `role_pack`/`builtin_bank` is an authored fallback.

For the first technical question we pick, for each still-unasked JD requirement, the best
candidate by (source tier, lexical fit, frozen order). A role-pack question is allowed when it is
the best candidate for its own requirement; a pure generated question is not allowed to displace
a sourced/private one without a recorded fallback.
"""
from ..question_banks.ranking import keywords, score_topic
from .jd_coverage import next_topics

SOURCE_TIERS = {
    'saved_experience': 0,
    'public_experience': 0,
    'wiki': 0,
    'private_bank': 1,
    'jd_generated': 2,
    'role_pack': 3,
    'builtin_bank': 3,
}
PREFERRED_TIERS = frozenset(range(0, 3))
JD_REUSE_SOURCES = frozenset({'saved_experience', 'public_experience', 'wiki', 'private_bank'})


def source_of(topic):
    if not topic:
        return 'role_pack'
    if topic.get('wiki'):
        return 'wiki'
    if topic.get('experience_reference'):
        return 'public_experience'
    if topic.get('saved_experience'):
        return 'saved_experience'
    origin = str((topic.get('bank_item') or {}).get('origin') or '')
    if origin == 'private':
        return 'private_bank'
    if origin == 'builtin':
        return 'builtin_bank'
    if topic.get('generated'):
        return 'jd_generated'
    return 'role_pack'


def tier_of(topic):
    return SOURCE_TIERS[source_of(topic)]


def unmatched_source_ids(scope):
    """Keep fallback from reopening unmatched bank/Wiki topics in normal JD training."""
    coverage = scope.get('jd_coverage')
    if (not coverage or (scope.get('target') or {}).get('kind') not in ('user_jd', 'selected_job')
            or scope.get('experience_selection') or scope.get('focus')):
        return set()
    linked = {identity for row in coverage for identity in row['candidates']}
    return {identity for identity, topic in scope['pack']['topics'].items()
            if identity not in linked and source_of(topic) in JD_REUSE_SOURCES}


def _query(scope):
    context = scope.get('training_context') or {}
    return keywords(context.get('jd_text') or '') | keywords(context.get('direction') or '')


def ranked_candidates(scope, *, preferred_only=False):
    """Return every candidate for the unasked core requirements, best order first.

    Each item is `{id, source, tier, requirement_id, score}`. The caller can group by
    `requirement_id`; `preferred_candidate_ids` keeps all candidates tied for the best tier per
    requirement, so two sourced variants can both stay in the short list.
    """
    pack = scope.get('pack') or {}
    topics = pack.get('topics') or {}
    order = pack.get('topic_order') or list(topics)
    position = {identity: index for index, identity in enumerate(order)}
    asked = {question.get('topic_id') for question in scope.get('question_history') or []}
    query = _query(scope)
    coverage = scope.get('jd_coverage') or []
    rows = next_topics(coverage, scope.get('question_history') or []) if coverage else []

    def value(identity, requirement_id=None):
        topic = topics.get(identity) or {}
        source = source_of(topic)
        tier = SOURCE_TIERS[source]
        return {'id': identity, 'source': source, 'tier': tier,
                **({'requirement_id': requirement_id} if requirement_id else {}),
                'score': score_topic(topic, query)}

    picked = []
    if rows:
        for row_index, row in enumerate(rows):
            for identity in row['candidates']:
                if identity in asked or identity not in topics:
                    continue
                picked.append((row_index, value(identity, row['id'])))
    else:
        unmatched = unmatched_source_ids(scope)
        for identity in order:
            if identity in asked or identity in unmatched or identity == 'project' or identity not in topics:
                continue
            item = value(identity)
            # Without JD coverage an old/direction-only session must not invent a saved/private
            # preference from an unrelated topic; generated and role-pack topics keep the old
            # fallback behavior. A private item without any JD was never preferred before, but a
            # selected experience source is itself the opening preference.
            if query and item['source'] in JD_REUSE_SOURCES \
                    and item['score'] <= 0:
                continue
            if not query and item['source'] == 'private_bank' and not scope.get('experience_selection'):
                continue
            picked.append((position.get(identity, 10**6), item))

    picked.sort(key=lambda pair: (pair[0], pair[1]['tier'], -pair[1]['score'],
                                  position.get(pair[1]['id'], 10**6)))
    seen, result = set(), []
    for _, item in picked:
        if item['id'] in seen:
            continue
        seen.add(item['id'])
        if preferred_only and item['tier'] not in PREFERRED_TIERS:
            continue
        result.append(item)
    return result


def _best_per_row(scope, *, include_optional=True):
    ranked = ranked_candidates(scope)
    if not scope.get('jd_coverage'):
        return [item for item in ranked if item['tier'] in PREFERRED_TIERS]
    optional = {row['id'] for row in scope['jd_coverage'] if row.get('importance') == 'optional'}
    rows = {}
    for item in ranked:
        requirement_id = item.get('requirement_id')
        if include_optional or requirement_id not in optional:
            rows.setdefault(requirement_id, []).append(item)
    picked = []
    for items in rows.values():
        best = min(item['tier'] for item in items)
        picked.extend(item for item in items if item['tier'] == best)
    return picked


def displayed_candidates(scope, *, limit=6):
    """The short list shown to the model; role-pack fallbacks stay in `alternatives`."""
    selected = _best_per_row(scope, include_optional=False)
    core = {row['id'] for row in scope.get('jd_coverage') or [] if row.get('importance') == 'core'}
    has_open_core = any(item.get('requirement_id') in core for item in selected)
    return [item for item in selected if item['tier'] in PREFERRED_TIERS
            and (not has_open_core or item.get('requirement_id') in core)][:limit]


def preferred_candidate_ids(scope, *, limit=6):
    """Non-role candidates that should be displayed as the first technical choice."""
    return [item['id'] for item in displayed_candidates(scope, limit=limit)]


def allowed_candidate_ids(scope, *, limit=8):
    """Best-tier opening candidates that may require a reason to skip."""
    return [item['id'] for item in _best_per_row(scope, include_optional=False)[:limit]]


def opening_candidate_ids(scope, *, limit=8):
    """Ordered ids for the scripted interviewer: best candidates first, then role-pack order."""
    picked = [item['id'] for item in _best_per_row(scope)[:limit]]
    order = (scope.get('pack') or {}).get('topic_order') or []
    asked = {question.get('topic_id') for question in scope.get('question_history') or []}
    unmatched = unmatched_source_ids(scope)
    for identity in order:
        if identity not in picked and identity != 'project' and identity not in asked and identity not in unmatched:
            picked.append(identity)
    return picked
