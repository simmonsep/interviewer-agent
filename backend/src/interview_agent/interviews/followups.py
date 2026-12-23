"""A turn-local follow-up anchored to the answer the server just received."""

from hashlib import sha256
import re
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
    # A prompt-only scope (a skill preview, an old snapshot) may carry no policy.
    policy = scope.get('policy') or {}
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
            or len(scope.get('question_history') or []) >= policy.get('max_questions', 0)):
        return False
    return True


def compares_answer(scope):
    return ((scope.get('policy') or {}).get('adaptive_followup_version') in _COMPARISON_VERSIONS
            and can_propose(scope))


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


def decision_choices(scope, comparison, view):
    """Experimental previews only. Submission still uses the normal tool contract."""
    choices = []
    if probe := comparison.get('registered_probe_id'):
        choices.append({'kind': 'registered_followup', 'question_id': probe})
    elif focuses := comparison.get('available_project_focuses'):
        choices.append({'kind': 'registered_followup', 'project_focuses': focuses[:3]})

    clues = []
    for match in re.finditer(r'[^。！？；\r\n\x00]+', scope['answer']['text']):
        clause = match.group().strip()
        if (6 <= len(clause) <= 90
                and re.search(r'没有|还没|尚未|无法|不能|不确定|不清楚|只在|但仍|但是', clause)
                and clause not in clues):
            clues.append(clause)
            if len(clues) == 3:
                break
    choices.append({'kind': 'answer_followup', 'clue_quotes': clues})

    asked = set(view['working_state']['asked_topics'])
    suggested = (view.get('suggested_topics') or []) + view['topics']
    next_topics = {}
    for topic in suggested:
        identity = topic['id']
        if identity in asked or identity == 'project' or identity in next_topics:
            continue
        next_topics[identity] = {'id': identity, 'title': topic['title'][:80]}
        if len(next_topics) == 3:
            break
    if next_topics:
        choices.append({'kind': 'switch_topic', 'topics_to_read': list(next_topics.values())})
    return choices


def _question_key(text):
    return ''.join(c for c in normalize('NFKC', text).casefold() if c.isalnum())


def cite_with_reason(scope, proposal):
    """Return the candidate ID and a bounded reason when it is rejected.

    The reason is diagnostic only: it never contains answer or question text and
    never changes the acceptance rule. Callers that only need the ID use `cite`.
    """
    if not can_propose(scope):
        return None, 'not_proposable'
    answer = scope['answer']
    quote = proposal.answer_quote.strip()
    question = proposal.question.strip()
    if proposal.answer_id != answer['id']:
        return None, 'answer_id_mismatch'
    if len(quote) < 6:
        return None, 'quote_too_short'
    if quote not in answer['text']:
        return None, 'quote_not_verbatim'
    if any(char in quote + question for char in '\r\n\x00'):
        return None, 'control_char'
    key = _question_key(question)
    if not key:
        return None, 'question_empty'
    marks = sum(question.count(mark) for mark in '?？')
    if marks != 1:
        return None, 'question_not_single'
    if question[-1:] not in '?？':
        return None, 'question_not_ending'
    current = scope['current_question']
    compare = scope['policy'].get('adaptive_followup_version') in _COMPARISON_VERSIONS
    anchor_key = _question_key(quote)
    for previous in scope['question_history']:
        earlier = (previous.get('adaptive_followup') or {}).get('question') or previous['text']
        if _question_key(earlier) == key:
            return None, 'question_duplicate'
        if (compare and previous['topic_id'] == current['topic_id']
                and (not anchor_key or anchor_key in _question_key(previous['text']))):
            return None, 'question_duplicate'
    registered = scope['pack']['topics'].get(current['topic_id'], {})
    if any(_question_key(registered.get(kind) or '') == key for kind in ('base', 'probe', 'retest')):
        return None, 'registered_duplicate'
    fingerprint = sha256(f"{current['id']}:{answer['id']}:{key}".encode()).hexdigest()[:24]
    return f'followup-{fingerprint}', None


def cite(scope, proposal):
    """Return the stable candidate ID if the quote and the new question pass validation."""
    return cite_with_reason(scope, proposal)[0]


def is_adaptive(question):
    return bool(question and question.get('source') == ADAPTIVE_SOURCE)


def prompt_reference(question):
    return {'id': question['question_id'], 'text': question['text'],
            'origin': 'answer_followup_prompt', 'url': None}
