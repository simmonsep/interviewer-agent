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


UNRESOLVED = ('needs_probe', 'inconclusive')
MASTERED = ('supported_in_this_answer',)


def stage_bias(scope):
    """Deterministic priority deltas from the frozen stage and its valid prior observations.

    Negative moves a topic earlier. Only metadata from valid, un-withdrawn, non-assisted
    observations is used, and only for a continuous stage: an independent stage returns no
    bias even if a caller hands it prior rows, so both modes keep the same input boundary.
    """
    stage = scope.get('stage') or {}
    if not stage:
        return {}
    delta = {}
    if stage.get('assessment_type') in ('hr', 'business_judgement'):
        # A stage-type round asks its own topics first, whatever the history policy.
        prefix = 'hr-' if stage['assessment_type'] == 'hr' else 'biz-'
        for topic in (scope.get('pack') or {}).get('topics') or {}:
            if str(topic).startswith(prefix):
                delta[topic] = -20
    if stage.get('history_policy') != 'continuous':
        return delta
    for item in scope.get('prior_observations') or ():
        if item.get('assisted') or not item.get('topic_id'):
            continue
        topic = item['topic_id']
        if item.get('label') in UNRESOLVED:
            delta[topic] = min(delta.get(topic, 0), -10)
        elif item.get('label') in MASTERED:
            delta[topic] = max(delta.get(topic, 0), 5)
    # A stage that explicitly wants depth or transfer keeps mastered topics in play.
    focus = set((stage.get('policy') or {}).get('focus') or ())
    if {'depth', 'transfer'} & focus:
        delta = {topic: (0 if value > 0 else value) for topic, value in delta.items()}
    return delta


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
    bias = stage_bias(scope)
    if bias:
        # Stable, and never across source tiers: the admission rule prefers a generated
        # question over a role-pack fallback, so the bias may only reorder within a tier.
        result.sort(key=lambda item: (item['tier'], bias.get(item['id'], 0)))
    if _depth_stage(scope):
        # A depth round prefers a concrete scenario with a JD link over a generic
        # definition; the rest keeps its order (bounded fallback when none qualifies).
        result.sort(key=lambda item: 0 if scenario_qualified(scope, item['id']) else 1)
    if scope.get('style_profile_mode') == 'on':
        # Style profile on: a small deterministic weight inside one priority group only.
        from .style_profile import apply_style_weight
        result = apply_style_weight(scope, result)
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


def scenario_qualified(scope, identity):
    """Whether this topic gives a depth round a concrete business scenario with a constraint.

    A generated scenario question tied to a JD requirement qualifies, and so does an
    authored scenario topic (it states its scenario and constraint itself - the only
    reachable kind under profile=quick). A pure definition question does not qualify,
    even when JD-linked.
    """
    topic = ((scope.get('pack') or {}).get('topics') or {}).get(identity) or {}
    if topic.get('scenario') is True:
        return True
    generated = topic.get('generated') or {}
    return generated.get('kind') == 'scenario' and bool(generated.get('target_requirement_id'))


def _depth_stage(scope):
    return ((scope.get('stage') or {}).get('assessment_type')) == 'technical_depth'


def _scenario_first(scope, identities):
    """Stable: qualified scenario topics first, everything else keeps its order."""
    if not _depth_stage(scope):
        return identities
    ordered = list(identities)
    ordered.sort(key=lambda identity: 0 if scenario_qualified(scope, identity) else 1)
    return ordered


def _stage_topic_ids(scope):
    """Authored topics of the current stage type (HR / business), if any."""
    kind = ((scope.get('stage') or {}).get('assessment_type'))
    prefix = {'hr': 'hr-', 'business_judgement': 'biz-'}.get(kind)
    if not prefix:
        return []
    return [identity for identity in ((scope.get('pack') or {}).get('topics') or {})
            if str(identity).startswith(prefix)]


def allowed_candidate_ids(scope, *, limit=8):
    """Best-tier opening candidates that may require a reason to skip.

    A stage-type round (HR, business) also allows its own authored topics: the JD
    coverage of a technical job must not forbid the HR or business conversation. In an
    HR round only the HR topics are admitted - a technical quiz is not an HR interview.
    If every allowed candidate was already asked in an earlier stage, the unasked pack
    topics are admitted too (a bounded widening, so a repeat is never the only choice).
    """
    stage_topics = _stage_topic_ids(scope)
    if ((scope.get('stage') or {}).get('assessment_type')) == 'hr' and stage_topics:
        return stage_topics
    preferred = [item['id'] for item in _best_per_row(scope, include_optional=False)[:limit]]
    topics = (scope.get('pack') or {}).get('topics') or {}
    # An offered, active Wiki question is a legitimate candidate in the same pool: it is
    # admitted next to the ranked best (no quota, no forced choice), so a model or the
    # scripted runner may pick it when it fits the opening better.
    wiki = [identity for identity in (scope.get('pack') or {}).get('topic_order') or ()
            if (topics.get(identity) or {}).get('wiki')]
    if wiki:
        preferred = [*dict.fromkeys([*wiki, *preferred])]
    prior = _prior_question_keys(scope)
    if prior and preferred and all(_opening_asked(topics.get(identity), prior, identity)
                                   for identity in preferred):
        widened = [identity for identity in (scope.get('pack') or {}).get('topic_order') or ()
                   if not _opening_asked(topics.get(identity), prior, identity)]
        preferred = [*preferred, *widened]
    return [*stage_topics, *preferred]


def _prior_question_keys(scope):
    """Stable identities of questions asked in earlier stages: id and normalized text."""
    keys = set()
    for item in scope.get('prior_questions') or ():
        if item.get('question_id'):
            keys.add(str(item['question_id']))
        text = ' '.join(str(item.get('text') or '').split()).casefold()
        if text:
            keys.add(text)
    return keys


def _opening_asked(topic, prior, identity=None):
    """Whether the topic's opening (base) question was already asked.

    Works for a topic view (``questions``) and for the raw pack topic (``base``):
    the identity is the question id or the normalized text. The raw topic has no
    question list, so its stable id is derived from the topic identity.
    """
    if not prior:
        return False
    if identity and f'{identity}-base' in prior:
        return True
    for question in (topic or {}).get('questions') or ():
        if question.get('kind') != 'base':
            continue
        if str(question.get('id') or '') in prior:
            return True
        text = ' '.join(str(question.get('text') or '').split()).casefold()
        if text and text in prior:
            return True
    text = ' '.join(str((topic or {}).get('base') or '').split()).casefold()
    return bool(text) and text in prior


def opening_candidate_ids(scope, *, limit=8):
    """Ordered ids for the scripted interviewer: best candidates first, then role-pack order."""
    picked = [item['id'] for item in _best_per_row(scope)[:limit]]
    order = (scope.get('pack') or {}).get('topic_order') or []
    asked = {question.get('topic_id') for question in scope.get('question_history') or []}
    unmatched = unmatched_source_ids(scope)
    for identity in order:
        if identity not in picked and identity != 'project' and identity not in asked and identity not in unmatched:
            picked.append(identity)
    bias = stage_bias(scope)
    if bias:
        # Reorder only inside the allowed set: the first opening candidate must stay
        # admissible, otherwise the server rejects the submission and the turn is wasted.
        # With no allowed set (no JD coverage) nothing constrains the order.
        allowed = set(allowed_candidate_ids(scope))
        if allowed:
            head = sorted((identity for identity in picked if identity in allowed),
                          key=lambda identity: bias.get(identity, 0))
            queue = iter(head)
            picked = [next(queue) if identity in allowed else identity for identity in picked]
        else:
            picked.sort(key=lambda identity: bias.get(identity, 0))
    stage_topics = _stage_topic_ids(scope)
    if stage_topics:
        # A stage-type round opens with its own topics whatever the JD coverage says.
        picked = [*stage_topics, *[identity for identity in picked if identity not in stage_topics]]
    prior = _prior_question_keys(scope)
    if prior:
        # Do not re-ask an original question from an earlier stage. The topic is not
        # banned: other questions of it remain for follow-ups, and if every opening
        # candidate was asked the list is left unchanged (bounded degradation).
        topics = (scope.get('pack') or {}).get('topics') or {}
        kept = [identity for identity in picked if not _opening_asked(topics.get(identity), prior, identity)]
        if kept:
            picked = kept
    return _scenario_first(scope, picked)
