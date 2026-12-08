"""JD practice questions proposed by the planner, with no verified answer key."""
from hashlib import sha256
import json
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StringConstraints, ValidationError

from interview_agent.contracts.common import Contract
from .simulation import FULL_MAX_QUESTIONS

MAX_GENERATED_QUESTIONS = 9
MAX_GENERATED_PROBES = 3
EXTENDED_GENERATED_QUESTIONS = 12
EXTENDED_GENERATED_PROBES = 8
GENERATED_SOURCE = 'jd_generated'
WIKI_SOURCE = 'wiki_reused'
QUOTE_LIMIT = 120


class GeneratedQuestion(Contract):
    model_config = ConfigDict(strict=True, extra='ignore')

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]
    probe: Annotated[str, StringConstraints(strip_whitespace=True, max_length=400)] = ''
    target_quote: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=QUOTE_LIMIT)]
    target_requirement_id: str = Field(default='', max_length=32)
    kind: Literal['knowledge', 'scenario'] = 'scenario'
    difficulty: Literal['foundation', 'intermediate', 'advanced'] = 'intermediate'
    source_id: str = Field(default='', max_length=48)
    source_quote: str = Field(default='', max_length=300)
    experience_id: str = Field(default='', max_length=48)
    experience_quote: str = Field(default='', max_length=240)


def _question_key(text):
    return ''.join(character for character in text.casefold() if character.isalnum())


def generation_limit(max_questions):
    return EXTENDED_GENERATED_QUESTIONS if max_questions > FULL_MAX_QUESTIONS else MAX_GENERATED_QUESTIONS


def generation_probe_limit(max_questions):
    """Probes share the same session slots as bases; coverage wins in short sessions."""
    return EXTENDED_GENERATED_PROBES if max_questions > FULL_MAX_QUESTIONS else MAX_GENERATED_PROBES


def _bounded_quote(value, target_text):
    """Shorten a verbatim but over-long target quote instead of discarding the question.

    F07Z-271: on English job descriptions the planner often quotes the whole requirement line
    (121-233 characters). The span is still verbatim, so trimming it to the storage bound keeps
    both the question and its anchor. Only spans already present in the target are shortened;
    a fabricated long quote is left to fail validation as before.
    """
    if not isinstance(value, str) or not target_text:
        return value, False
    quote = value.strip()
    if len(quote) <= QUOTE_LIMIT or quote not in target_text:
        return value, False
    window = quote[:QUOTE_LIMIT]
    cut = window.rfind(' ')
    if cut >= QUOTE_LIMIT // 2:
        window = window[:cut]
    window = window.rstrip()
    if not window:
        return value, False
    return window, True


def accepted_questions(values, basis, *, limit=MAX_GENERATED_QUESTIONS, probe_limit=None,
                       diagnostics=None):
    """Retain bounded, distinct questions anchored in the target shown to the planner.

    `diagnostics` is an optional dict filled with counters and stable codes only (no question
    text, no job text). F07Z-268: without it, "the model proposed nothing" and "everything it
    proposed was rejected" both froze as a valid zero-question plan.
    """
    def count(code):
        if diagnostics is not None:
            diagnostics[code] = diagnostics.get(code, 0) + 1

    if not basis or not isinstance(values, list):
        return []
    seen = {_question_key(text) for text in basis.get('known_questions', basis.get('existing_questions', []))}
    accepted = []
    if diagnostics is not None:
        diagnostics['proposed'] = len(values)
        if len(values) > limit:
            diagnostics['over_limit'] = len(values) - limit
    for value in values[:limit]:
        if isinstance(value, dict):
            # A malformed optional citation must not discard a valid question.
            limits = {'source_id': 48, 'source_quote': 300, 'experience_id': 48, 'experience_quote': 240,
                      'target_requirement_id': 32}
            value = {key: entry for key, entry in value.items()
                     if key not in limits or (isinstance(entry, str) and len(entry) <= limits[key])}
            quote, shortened = _bounded_quote(value.get('target_quote'), basis.get('text') or '')
            if shortened:
                value = {**value, 'target_quote': quote}
                count('quote_trimmed')
        try:
            item = GeneratedQuestion.model_validate(value)
        except ValidationError:
            count('shape_invalid')
            continue
        anchor = _question_key(item.target_quote)
        key = _question_key(item.question)
        if not anchor:
            count('empty_anchor')
            continue
        if item.target_quote not in basis['text']:
            count('anchor_not_in_target')
            continue
        if not key:
            count('empty_question')
            continue
        if key in seen:
            count('duplicate')
            continue
        seen.add(key)
        probe_key = _question_key(item.probe)
        if probe_key and probe_key not in seen:
            seen.add(probe_key)
        else:
            item = item.model_copy(update={'probe': ''})
        accepted.append(item)
    if probe_limit is not None:
        kept = 0
        for index, item in enumerate(accepted):
            if not item.probe:
                continue
            if kept < probe_limit:
                kept += 1
            else:
                accepted[index] = item.model_copy(update={'probe': ''})
                count('probe_over_limit')
    if diagnostics is not None:
        diagnostics['accepted'] = len(accepted)
    return accepted


def question_topics(questions, target_kind):
    topics = {}
    for item in questions:
        identity_fields = {key: value for key, value in item.items()
                           if key not in ('public_reference', 'experience_reference', 'target_requirement_id')}
        encoded = json.dumps(identity_fields, sort_keys=True, ensure_ascii=False).encode('utf-8')
        identity = 'g-' + sha256(encoded).hexdigest()[:32]
        topics[identity] = {
            'title': item['title'], 'base': item['question'], 'probe': item['probe'],
            'retest': '', 'url': '', 'reference': '', 'has_reference': False,
            'origin': GENERATED_SOURCE,
            'generated': {
                **{key: item[key] for key in ('kind', 'difficulty', 'target_quote')},
                **({'target_requirement_id': item['target_requirement_id']} if item.get('target_requirement_id') else {}),
                'target_kind': target_kind,
            },
            **({'public_reference': item['public_reference']} if item.get('public_reference') else {}),
            **({'experience_reference': item['experience_reference']} if item.get('experience_reference') else {}),
            **({'wiki': item['wiki']} if item.get('wiki') else {}),
        }
    return topics
