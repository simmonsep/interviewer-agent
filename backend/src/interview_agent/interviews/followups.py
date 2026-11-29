"""A turn-local follow-up anchored to the answer the server just received."""

from hashlib import sha256
from typing import Annotated
from unicodedata import normalize

from pydantic import Field

from interview_agent.contracts.common import Contract
from interview_agent.contracts.practice import UuidString

from .simulation import is_closing
from .familiarity import is_familiarity

ADAPTIVE_VERSION = 'answer-grounded-v2'
LEGACY_ADAPTIVE_VERSION = 'answer-grounded-v1'
EXPERIMENTAL_ADAPTIVE_VERSION = 'answer-grounded-v3'
ADAPTIVE_SOURCE = 'answer_followup'

_COMPARISON_VERSIONS = (ADAPTIVE_VERSION, EXPERIMENTAL_ADAPTIVE_VERSION)


class AdaptiveFollowup(Contract):
    answer_id: UuidString
    answer_quote: Annotated[str, Field(min_length=1, max_length=90)]
    question: Annotated[str, Field(min_length=1, max_length=180)]


def can_propose(scope):
    policy = scope['policy']
    current = scope.get('current_question')
    answer = scope.get('answer')
    if (policy.get('adaptive_followup_version') not in (LEGACY_ADAPTIVE_VERSION, *_COMPARISON_VERSIONS)
            or policy.get('profile') != 'full' or policy.get('mode') != 'interview'
            or not current or not answer
            or is_familiarity(current)
            or answer.get('question_id') != current['id']
            or current.get('origin') == 'practice_record'
            or (scope.get('experience_selection') or {}).get('scope') == 'only'
            or is_closing(policy, scope.get('remaining_seconds'))
            or len(scope['question_history']) >= policy['max_questions']):
        return False
    return True


def compares_answer(scope):
    return scope['policy'].get('adaptive_followup_version') in _COMPARISON_VERSIONS and can_propose(scope)


def comparison_options(scope, current_topic):
    """Point to usable registered options beside the unmodified current answer."""
    current = scope['current_question']
    history = scope['question_history']
    used_ids = {question['question_id'] for question in history}
    available_probe = next((question['id'] for question in current_topic['questions']
                            if question['kind'] == 'probe' and question['text']
                            and question['id'] not in used_ids), None)
    options = {'answer_id': scope['answer']['id'], 'registered_probe_id': available_probe}
    if current['topic_id'] == 'project':
        used_focuses = {question.get('project_focus') for question in history
                        if question.get('fact_id') == current['fact_id']}
        options['available_project_focuses'] = [
            focus for focus in current_topic['project_focuses'] if focus not in used_focuses]
    return options


def _question_key(text):
    return ''.join(c for c in normalize('NFKC', text).casefold() if c.isalnum())


def cite(scope, proposal):
    """Return the stable candidate ID if the quote and the new question pass validation."""
    if not can_propose(scope):
        return None
    answer = scope['answer']
    quote = proposal.answer_quote.strip()
    question = proposal.question.strip()
    marks = sum(question.count(mark) for mark in '?？')
    key = _question_key(question)
    if (proposal.answer_id != answer['id'] or len(quote) < 6 or quote not in answer['text']
            or any(char in quote + question for char in '\r\n\x00')
            or not key or marks != 1 or question[-1:] not in '?？'):
        return None
    current = scope['current_question']
    compare = scope['policy'].get('adaptive_followup_version') in _COMPARISON_VERSIONS
    anchor_key = _question_key(quote)
    for previous in scope['question_history']:
        earlier = (previous.get('adaptive_followup') or {}).get('question') or previous['text']
        if _question_key(earlier) == key:
            return None
        if (compare and previous['topic_id'] == current['topic_id']
                and (not anchor_key or anchor_key in _question_key(previous['text']))):
            return None
    registered = scope['pack']['topics'].get(current['topic_id'], {})
    if any(_question_key(registered.get(kind) or '') == key for kind in ('base', 'probe', 'retest')):
        return None
    fingerprint = sha256(f"{current['id']}:{answer['id']}:{key}".encode()).hexdigest()[:24]
    return f'followup-{fingerprint}'


def is_adaptive(question):
    return bool(question and question.get('source') == ADAPTIVE_SOURCE)


def prompt_reference(question):
    return {'id': question['question_id'], 'text': question['text'],
            'origin': 'answer_followup_prompt', 'url': None}
