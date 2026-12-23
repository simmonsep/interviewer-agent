"""Deterministic interview context compilation (S02A).

The model view is derived from the frozen run snapshot, not from live business rows:

- the full history is still the authority (`validate_decision` runs on it), and
- this module only decides what may enter the model request.

Two contracts live here:

1. **Mode isolation.** A formal interview may read this session's questions, answers,
   coverage and the current topic's references. It may not read cross-session coaching
   advice, past answer keys or historical weakness summaries; coaching may read the same
   account/goal/role history that is not retracted. The last check happens here, so an old
   snapshot that already froze cross-session rows still cannot reach the model.
2. **Stable clues instead of free text.** When an early question leaves the recent window,
   the model still gets its topic, question/answer/observation IDs and whether it was
   assisted. It never gets a model-written summary of them.

No model call, no database access, no clock: the same snapshot always compiles to the same
view (`context_version` is part of the output).
"""
from __future__ import annotations

import json

from .catalog import topic
from .familiarity import is_familiarity
from .contracts import question_coverage
from .followups import compares_answer, comparison_options, is_adaptive

CONTEXT_VERSION = 'interview-context-v1'
# Protected: never trimmed, whatever the budget. The current answer and the confirmed facts
# are the evidence the model must judge; trimming them would change the judgement silently.
PROTECTED_KEYS = ('policy', 'facts', 'answer', 'current_question', 'assisted_topics')
RECENT_QUESTIONS = 6
RECENT_OBSERVATIONS = 6
QUESTION_TEXT_LIMIT = 50
OBSERVATION_TEXT_LIMITS = (('summary', 90), ('answer_quote', 60))
# Only the stable identity of a past turn enters the model view: the source metadata
# (bank item, Wiki version, generated/reference blocks) is replay material, not a clue
# the model can act on, and it dominated the stage-2 request.
HISTORY_KEYS = ('id', 'topic_id', 'question_id', 'kind', 'text', 'assisted', 'fact_id',
                'parent_question_id')
OBSERVATION_KEYS = ('id', 'topic_id', 'label', 'summary', 'answer_quote', 'answer_id',
                    'origin', 'assisted', 'source_session_id')
# F07Z-167 Phase 2: the earliest answered rounds leave the recent window but must stay
# traceable by id. Anchors carry a bounded excerpt of the user's own answer, never a summary.
EARLY_ANCHORS = 3
ANCHOR_TEXT_LIMIT = 120
ANSWER_READ_LIMIT = 400
# The hard request cap lives in the billing policy: 32 KiB for the classic policy and
# 64 KiB for the interview policy (FULL_INTERVIEW_PAYLOAD_BYTES in interviews/billing.py).
# This is a soft budget for the compiled scope only: it leaves room for the tools schema,
# the system prompt, the current topic and one topic read under either cap. The provider
# enforces the hard cap, and compact_scope_message() recovers space when the whole
# request exceeds it.
FULL_SCOPE_BUDGET_BYTES = 10_000


def mode_of(scope):
    return (scope.get('policy') or {}).get('mode') or 'interview'


# The server tags the two sources explicitly when it freezes the run payload. An entry with no
# recognisable tag was already frozen into *this* run, so it is treated as current-session data;
# only the explicit cross-session marker is what mode isolation removes.
CROSS_SESSION_ORIGIN = 'prior_observation_to_retest'
THIS_SESSION_ORIGIN = 'this_session_observation'


def _foreign_session(scope, item):
    """Defense in depth: a source session that is not this session is cross-session.

    Only compares when both ids exist, so an older snapshot without session ids keeps
    its documented origin-tag behaviour and legitimate rows are never dropped.
    """
    if mode_of(scope) == 'coaching':
        return False
    current = str(scope.get('session_id') or '')
    source = str(item.get('source_session_id') or '')
    return bool(current and source and current != source)


def cross_session(scope):
    """Observations the server explicitly froze from another session of this goal/role."""
    return [item for item in scope.get('prior_observations') or []
            if item.get('origin') == CROSS_SESSION_ORIGIN or _foreign_session(scope, item)]


def this_session(scope):
    return [item for item in scope.get('prior_observations') or []
            if item.get('origin') != CROSS_SESSION_ORIGIN and not _foreign_session(scope, item)]


def _history_view(scope, truncated):
    history = []
    for question in (scope['question_history'] or [])[-RECENT_QUESTIONS:]:
        copied = {key: question[key] for key in HISTORY_KEYS if key in question}
        if isinstance(copied.get('text'), str) and len(copied['text']) > QUESTION_TEXT_LIMIT:
            copied['text'] = copied['text'][:QUESTION_TEXT_LIMIT]
            truncated.append('question_history.' + str(question.get('id')) + '.text')
        history.append(copied)
    if len(scope['question_history'] or []) > RECENT_QUESTIONS:
        truncated.append('question_history.latest_6_only')
    return history


def _observation_view(observations, truncated, prefix):
    memory = []
    for item in observations[-RECENT_OBSERVATIONS:]:
        copied = {key: item[key] for key in OBSERVATION_KEYS if key in item}
        for key, limit in OBSERVATION_TEXT_LIMITS:
            if isinstance(copied.get(key), str) and len(copied[key]) > limit:
                copied[key] = copied[key][:limit]
                truncated.append(prefix + '.' + str(copied.get('id')) + '.' + key)
        memory.append(copied)
    if len(observations) > RECENT_OBSERVATIONS:
        truncated.append(prefix + '.latest_6_only')
    return memory


def early_anchors(scope, truncated=None):
    """The first answered rounds, reduced to ids plus a bounded excerpt of the original answer.

    The anchor is what lets round ten point back at round one after the recent window moved on;
    `read_answer` can then return more of that exact answer, still by id and still this session.
    """
    anchors = []
    for item in (scope.get('answers') or [])[:EARLY_ANCHORS]:
        text = str(item.get('text') or '')
        anchor = {'answer_id': item.get('id'), 'question_id': item.get('question_id'),
                  'topic_id': item.get('topic_id'), 'assisted': bool(item.get('assisted')),
                  'text': text[:ANCHOR_TEXT_LIMIT]}
        if len(text) > ANCHOR_TEXT_LIMIT:
            anchor['text_truncated'] = True
            if truncated is not None:
                truncated.append('early_anchors.' + str(item.get('id')) + '.text')
        anchors.append(anchor)
    return anchors


def read_answer(scope, identity):
    """Return a bounded excerpt of one original answer in this session.

    Unknown ids are refused rather than guessed: the id must match an answer event frozen into
    this run snapshot, so a model cannot pull another session's or a fabricated answer.
    """
    for item in scope.get('answers') or []:
        if str(item.get('id')) == str(identity):
            text = str(item.get('text') or '')
            return {'answer_id': item.get('id'), 'question_id': item.get('question_id'),
                    'topic_id': item.get('topic_id'), 'assisted': bool(item.get('assisted')),
                    'text': text[:ANSWER_READ_LIMIT],
                    'truncated': len(text) > ANSWER_READ_LIMIT}
    raise KeyError('answer_not_in_session')


def working_state(scope, mode=None):
    """What the model must know even after the early turns left the recent window.

    Every clue keeps the IDs that lead back to the original question/answer/observation; it
    carries no free-form summary, so the model cannot invent detail the server never stored.
    """
    history = scope.get('question_history') or []
    asked_topics = list(dict.fromkeys(question.get('topic_id') for question in history if question.get('topic_id')))
    mode = mode or mode_of(scope)
    # A clue about another session's weakness is cross-session knowledge: coaching may reuse
    # it, a formal interview may not (its own session's clues stay).
    source = this_session(scope) if mode != 'coaching' else (
        (scope.get('prior_observations') or []) + this_session(scope))
    unresolved = []
    for item in source:
        if item.get('label') != 'needs_probe':
            continue
        clue = {'topic_id': item.get('topic_id'), 'observation_id': item.get('id'),
                'answer_id': item.get('answer_id'), 'origin': item.get('origin'),
                'assisted': bool(item.get('assisted'))}
        for optional in ('question_id', 'pack_version', 'source_session_id'):
            if item.get(optional):
                clue[optional] = item[optional]
        if clue not in unresolved:
            unresolved.append(clue)
    return {
        'asked_topics': asked_topics,
        'asked_question_ids': [question.get('id') for question in history if question.get('id')],
        'asked_candidate_question_ids': [question['question_id'] for question in history
                                         if question.get('question_id') and question.get('topic_id') != 'project'],
        'question_count': len(history),
        'remaining_questions': (scope.get('policy') or {}).get('max_questions', 0) - len(history),
        'coverage': question_coverage(scope),
        'assisted_topics': list(scope.get('assisted_topics') or []),
        'unresolved_clues': unresolved,
        'deadline_at': (scope.get('deadline_at') or None),
        # F07Z-167: structured long-round progress; skipped rounds are counted as asked and never
        # as wrong, and the profile/remaining time tell the model how much session is left.
        'skipped_question_ids': list(scope.get('skipped_question_ids') or []),
        'profile': (scope.get('policy') or {}).get('profile'),
        'remaining_seconds': scope.get('remaining_seconds'),
        # IDs only: a middle turn that fell out of the recent window (and the early
        # anchors) is still reachable through read_answer in a long session.
        'question_answer_ids': {
            str(item.get('question_id')): str(item.get('id'))
            for item in scope.get('answers') or ()
            if item.get('question_id') and item.get('id')},
    }


def compile_interview_context(scope, budget_bytes=None):
    """Return the deterministic model view for this frozen snapshot.

    `budget_bytes` (optional) is a soft budget for the serialised view. When it does not fit,
    loose material is dropped in a fixed order - cross-session evidence first, then old
    observation narration, then old question text - and every cut is recorded. The current
    answer, the confirmed facts and the current question are never dropped.
    """
    truncated = []
    view = {key: scope[key] for key in ('policy', 'facts', 'current_question', 'answer', 'assisted_topics')}
    if is_adaptive(view['current_question']):
        view['current_question'] = {key: value for key, value in view['current_question'].items()
                                    if key != 'adaptive_followup'}
    view['context_version'] = CONTEXT_VERSION
    view['mode'] = mode_of(scope)
    style = scope.get('style_profile') or {}
    if style.get('mode') in ('shadow', 'on'):
        # At most three compact hints (style, applicability, version) - no source text.
        view['style_profile'] = {'version': style.get('version'),
                                 'hints': (style.get('hints') or [])[:3]}
        if style.get('mode') == 'on':
            # `on` also injects one matching original template as a prompt hint.
            from .style_profile import shadow_followup
            suggestion = shadow_followup({**scope, 'style_profile_mode': 'on'},
                                          style.get('templates') or [])
            if suggestion:
                view['style_profile']['followup_template'] = suggestion['template']

    view['prior_written_results'] = [
        {key: item[key] for key in ('id', 'session_id', 'source_id', 'goal_version', 'topic_id', 'outcome',
                                    'qualification', 'policy') if key in item}
        for item in scope.get('prior_written_results') or []]
    for item, original in zip(view['prior_written_results'], scope.get('prior_written_results') or []):
        if original.get('comparison'):
            item['comparison'] = original['comparison']
        if original.get('application'):
            item['application'] = original['application']
    if scope.get('material_alignment'):
        view['material_alignment'] = scope['material_alignment']
    if scope.get('question_banks'):
        view['question_banks'] = scope['question_banks']
    view['application'] = scope.get('application')
    # 新增业务 1: candidate order for the interviewer (ids + titles only). The order comes from the
    # existing lexical ranking; the model still reads references itself and may ignore the list.
    context = scope.get('training_context') or {}
    pack = scope.get('pack') or {}
    core_available = set()
    if scope.get('jd_coverage'):
        from .jd_coverage import MAX_QUOTE_PREVIEW, next_topics, priority
        uncovered = next_topics(scope['jd_coverage'], scope.get('question_history') or [])
        order = pack.get('topic_order') or ()
        core_available = {identity for row in uncovered for identity in row['candidates']}
        # F07Z-193 review: adjacent practice topics only enter the recommendation after every
        # core candidate has been asked; otherwise the tail of a long session drifts to them.
        adjacent_allowed = not core_available
        view['unasked_jd_requirements'] = [
            {'id': row['id'], 'quote': row['quote'][:MAX_QUOTE_PREVIEW],
             **({'section': row['section']} if 'section' in row else {}),
             **({'importance': row['importance']} if 'importance' in row else {}),
             **({'user_preferred': True} if row.get('user_preferred') else {}),
             'topic_ids': [identity for identity in order if identity in row['candidates']][:3]
                          or list(row['candidates'])[:3],
             'adjacent_topic_ids': ([identity for identity in order
                                     if identity in (row.get('adjacent') or {})][:3]
                                    or list((row.get('adjacent') or {}))[:3]) if adjacent_allowed else []}
            for row in uncovered[:4]
        ]
        view['unasked_core_with_candidates'] = sum(priority(row) == 0 for row in uncovered)
        view['adjacent_candidates_allowed'] = adjacent_allowed
    if pack.get('topics'):
        from .candidates import displayed_candidates, unmatched_source_ids
        topics = pack['topics']
        unmatched = unmatched_source_ids(scope)
        # The topic map is stored as JSONB. The array is the frozen selection order.
        ordered_topics = {identity: topics[identity] for identity in (pack.get('topic_order') or topics)
                          if identity in topics and identity not in unmatched}
        from ..question_banks.ranking import suggest_topics
        if core_available:
            picked = [{'id': identity, 'title': str(ordered_topics[identity].get('title') or identity)}
                      for identity in ordered_topics if identity in core_available][:5]
        else:
            picked = suggest_topics(ordered_topics, jd_text=context.get('jd_text', ''),
                                    direction=context.get('direction', ''), limit=5)
        if picked:
            view['suggested_topics'] = picked
        generated = []
        for identity, item in ordered_topics.items():
            if not item.get('generated'):
                continue
            candidate = {'id': identity, 'title': item['title']}
            if item.get('public_reference'):
                candidate['has_public_reference'] = True
                if anchor := item['generated'].get('target_quote'):
                    candidate['reference_target_quote'] = anchor
            if item.get('wiki'):
                candidate['source'] = 'wiki'
                candidate['has_wiki'] = True
            if item.get('experience_reference'):
                candidate.setdefault('source', 'public_experience')
                candidate['has_experience_reference'] = True
            generated.append(candidate)
        if generated:
            view['generated_candidates'] = generated
        preferred = displayed_candidates(scope, limit=5)
        if preferred:
            titles = scope['pack']['topics']
            view['preferred_candidates'] = [
                {'id': item['id'], 'title': str(titles[item['id']].get('title') or item['id']),
                 'source': item['source'],
                 'has_reference': bool(titles[item['id']].get('has_reference'))}
                for item in preferred]
            # Plan §2.1.2: the role-pack backups are listed next to the preferred candidates so a
            # fallback can be judged by comparison. Ids and titles only, three at most.
            chosen = {item['id'] for item in preferred}
            backups = [tid for tid in scope['pack']['topic_order']
                       if tid not in chosen
                       and not titles[tid].get('generated') and not titles[tid].get('saved_experience')
                       and str(((titles[tid].get('bank_item') or {}).get('origin') or '')) != 'private']
            if backups:
                view['alternatives'] = [{'id': tid, 'title': str(titles[tid].get('title') or tid),
                                         'source': 'role_pack'} for tid in backups[:3]]
    # 新增业务 1 · B: offer one strategy the server picked deterministically. The interviewer may
    # take it or ignore it; a live run showed it does not reach for the corpus on its own.
    if scope.get('strategies') and (scope.get('answer') or scope.get('facts')):
        from .project_strategy import StrategyCard, choose_strategy
        cards = [StrategyCard(id=c['id'], title=c['title'],
                              applies_to=tuple(c.get('applies_to') or ()),
                              trigger=tuple(c.get('trigger') or ()),
                              dimensions=tuple(c.get('dimensions') or ()),
                              example_question=c.get('example_question') or '')
                 for c in scope['strategies']]
        anchor = ((scope.get('answer') or {}).get('text') or ''
                  or ' '.join(f.get('quote', '') for f in scope.get('facts') or []))
        jd = (scope.get('target') or {}).get('jd_text') or ''
        picked = choose_strategy(cards, anchor_text=anchor, jd_text=jd, dimension='verification',
                                 allow=bool(scope['policy'].get('allow_project_questions', True)))
        if picked:
            view['suggested_strategy'] = {'id': picked.id, 'title': picked.title,
                                          'example_question': picked.example_question}

    target = dict(scope['target'])
    for key, limit in (('text', 300), ('requirements', 300), ('title', 120)):
        if isinstance(target.get(key), str) and len(target[key]) > limit:
            target[key] = target[key][:limit]
            truncated.append('target.' + key)
    view['target'] = target

    view['question_history'] = _history_view(scope, truncated)
    view['early_anchors'] = early_anchors(scope, truncated)
    own = this_session(scope)
    view['prior_observations'] = _observation_view(own, truncated, 'prior_observations')

    cross = cross_session(scope)
    if mode_of(scope) == 'coaching':
        view['prior_evidence'] = _observation_view(cross, truncated, 'prior_evidence')
    else:
        # Formal interview: cross-session coaching/weakness material is not readable here,
        # even when an older snapshot already froze it into the run payload.
        view['prior_evidence'] = []
        if cross:
            truncated.append('prior_evidence.mode_isolated')
    # Kept as a top-level key for compatibility: the system prompt and existing tests read
    # `question_coverage` directly; the same value also lives in `working_state`.
    view['question_coverage'] = question_coverage(scope)
    view['working_state'] = working_state(scope, mode_of(scope))

    if len(truncated) > 10:
        truncated = truncated[:10] + ['truncated_more']
    view['model_view_truncation'] = truncated
    view['original_answer_and_confirmed_statements_truncated'] = False

    if budget_bytes is not None:
        _fit(view, budget_bytes)
    return view


def _size(view):
    return len(json.dumps(view, ensure_ascii=False, separators=(',', ':')).encode())


def _fit(view, budget_bytes, *, size=_size, mark_fit=True):
    """Drop loose material until the serialised view fits. Protected keys are never touched."""
    for cut in ('prior_evidence', 'prior_written_results', 'question_banks', 'material_alignment'):
        if size(view) <= budget_bytes:
            return
        if view.get(cut):
            view[cut] = [] if isinstance(view[cut], list) else None
            view['model_view_truncation'].append('budget.' + cut)
    if size(view) <= budget_bytes:
        return
    for item in view['prior_observations']:
        for key, _ in OBSERVATION_TEXT_LIMITS:
            if size(view) <= budget_bytes:
                return
            if isinstance(item.get(key), str) and len(item[key]) > 30:
                item[key] = item[key][:30]
                marker = 'budget.prior_observations.' + key
                if marker not in view['model_view_truncation']:
                    view['model_view_truncation'].append(marker)
    for item in view['question_history']:
        if size(view) <= budget_bytes:
            return
        if isinstance(item.get('text'), str) and len(item['text']) > 12:
            item['text'] = item['text'][:12]
            if 'budget.question_history.text' not in view['model_view_truncation']:
                view['model_view_truncation'].append('budget.question_history.text')
    # Older previews can go; working_state and early_anchors still expose stable event IDs.
    # A handoff or unresolved-probe observation is the high-signal part of the stage-2
    # context, so low-signal rows are dropped first and probes last.
    rows = view['prior_observations']
    if rows and size(view) > budget_bytes:
        view['model_view_truncation'].append('budget.prior_observations.low_signal_first')
        while rows and size(view) > budget_bytes:
            index = next((position for position, row in enumerate(rows)
                          if row.get('label') != 'needs_probe'), 0)
            if len(rows) == 1 and rows[0].get('label') == 'needs_probe':
                break  # keep the last high-signal handoff entry
            rows.pop(index)
    rows = view['question_history']
    if rows and size(view) > budget_bytes:
        view['model_view_truncation'].append('budget.question_history.oldest_first')
        while rows and size(view) > budget_bytes:
            rows.pop(0)
    for candidate in reversed(view.get('generated_candidates', [])):
        if size(view) <= budget_bytes:
            break
        if candidate.pop('reference_target_quote', None):
            marker = 'budget.generated_candidates.reference_target_quote'
            if marker not in view['model_view_truncation']:
                view['model_view_truncation'].append(marker)

    def cut(marker):
        if marker not in view['model_view_truncation']:
            view['model_view_truncation'].append(marker)

    # Inactive candidate previews: identity and order are enough to act on; their titles
    # are duplicated by the topic map.
    if size(view) > budget_bytes and view.get('alternatives'):
        view['alternatives'] = []
        cut('budget.alternatives.dropped')
    for key in ('preferred_candidates', 'suggested_topics'):
        for item in view.get(key) or ():
            if size(view) <= budget_bytes:
                break
            if item.pop('title', None) is not None:
                cut('budget.' + key + '.title')
    # JD previews keep the quote; secondary routing fields go first.
    for row in view.get('unasked_jd_requirements') or ():
        if size(view) <= budget_bytes:
            break
        if row.pop('adjacent_topic_ids', None) is not None:
            cut('budget.unasked_jd_requirements.adjacent_topic_ids')
        if size(view) > budget_bytes and isinstance(row.get('quote'), str) and len(row['quote']) > 60:
            row['quote'] = row['quote'][:60]
            cut('budget.unasked_jd_requirements.quote')
    current = view.get('current_topic') or {}
    for key in ('submission_note', 'question_text_policy'):
        if size(view) <= budget_bytes:
            break
        if current.pop(key, None) is not None:
            cut('budget.current_topic.' + key)
    for reference in current.get('references') or ():
        if size(view) <= budget_bytes:
            break
        if reference.pop('url', None) is not None:
            cut('budget.current_topic.references.url')
    # Previews whose identity is already in the topic map/working state.
    for key in ('preferred_candidates', 'suggested_topics'):
        if size(view) <= budget_bytes:
            break
        if view.get(key):
            view[key] = []
            cut('budget.' + key + '.dropped')
    # The target JD is context for decoding, not the evidence under judgement.
    for key, limit in (('text', 120), ('jd_text', 120), ('requirements', 120), ('title', 60)):
        if size(view) <= budget_bytes:
            break
        target = view.get('target') or {}
        if isinstance(target.get(key), str) and len(target[key]) > limit:
            target[key] = target[key][:limit]
            cut('budget.target.' + key)
    # The truncation log is metadata; bound it like the compile step does.
    if len(view['model_view_truncation']) > 10:
        view['model_view_truncation'] = view['model_view_truncation'][:10] + ['truncated_more']
    if mark_fit:
        view['model_view_truncation'].append('budget.exhausted' if size(view) > budget_bytes else 'budget.fitted')


def compact_scope_message(text, excess_bytes):
    """Recover space from a tool result already measured in the whole SDK request."""
    def string_bytes(content):
        # A string is already serialized: measuring it must count its own UTF-8 bytes,
        # not re-encode it (the old form escaped every quote and over-counted by ~1 KiB).
        value = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        return len(value.encode('utf-8'))

    def encode(view):
        # Whitespace is pure overhead in a model request: the same JSON parses either way,
        # and the spaced form was spending ~1 KiB of the 32 KiB budget.
        return json.dumps(view, ensure_ascii=False, separators=(',', ':'))

    original_bytes = string_bytes(text)
    target_bytes = original_bytes - excess_bytes
    view = json.loads(text)
    cuts = view['model_view_truncation']
    cuts[:] = [cut for cut in cuts if cut not in ('budget.fitted', 'budget.exhausted')]
    comparison = (view.get('current_topic') or {}).get('followup_comparison') or {}
    if comparison.pop('choices', None) is not None:
        cuts.append('budget.followup_choices')
    _fit(view, target_bytes, size=lambda value: string_bytes(encode(value)), mark_fit=False)
    if string_bytes(encode(view)) > target_bytes and view['early_anchors']:
        # Keep the ids required to re-read an early answer; its preview is optional.
        for anchor in view['early_anchors']:
            anchor.pop('text', None)
            anchor.pop('text_truncated', None)
        cuts.append('budget.early_anchors.ids_only')
    if string_bytes(encode(view)) > target_bytes:
        # Last resort: the identity lists stay traceable by count plus a bounded tail.
        state = view.get('working_state') or {}
        for key in ('asked_question_ids', 'asked_candidate_question_ids'):
            values = state.get(key) or []
            if len(values) > 5:
                state[key] = values[-5:]
                state[key + '_count'] = len(values)
                cuts.append('budget.working_state.' + key)
        pairs = state.get('question_answer_ids') or {}
        if len(pairs) > 8:
            state['question_answer_ids'] = dict(list(pairs.items())[-8:])
            state['question_answer_ids_count'] = len(pairs)
            cuts.append('budget.working_state.question_answer_ids')
    result = encode(view)
    if string_bytes(result) <= target_bytes:
        return result
    return None


def scope_view(scope):
    """Backward-compatible alias used by tests and older call sites."""
    return compile_interview_context(scope)


def current_topic_view(scope):
    """The current topic's prepared payload, with project references narrowed to the fact."""
    current = scope.get('current_question')
    if not current:
        return None
    prepared = topic(scope, current['topic_id'])
    if is_adaptive(current) or is_familiarity(current):
        prepared = {**prepared, 'has_reference': False, 'references': []}
    elif current['topic_id'] == 'project':
        prepared = {**prepared, 'references': [ref for ref in prepared['references']
                                               if ref['id'] == current.get('fact_id')]}
    if compares_answer(scope):
        prepared['followup_comparison'] = comparison_options(scope, prepared)
    return prepared
