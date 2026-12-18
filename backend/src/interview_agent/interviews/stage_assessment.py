"""Stage assessment dimensions for one interview observation (repair).

Attribution rules, all from structured fields the server already stores:

- A built-in question maps by its exact topic (and variant), never by round order.
- A follow-up inherits the dimension of the question it follows up
  (``parent_question_id``); a generic probe is not "fault diagnosis" just because it
  is a probe. When the parent cannot be resolved the dimension stays unknown.
- A dimension is ``covered`` only when the observation itself supports it: label
  ``supported_in_this_answer``, a stored evidence id, an unassisted answer, and an
  answer quote that appears verbatim in this session's answer text. A citation alone
  proves the quoted reference exists, not that the candidate demonstrated it.
- ``needs_probe``/``inconclusive``/assisted/server-unscored observations are process
  records and never mark a dimension covered.
- Old observations without this block are read as not covered; the original rows are
  untouched.
"""

DIMENSIONS = {
    'technical_basics': ('basics_accuracy', 'project_contribution'),
    'technical_depth': ('scenario_transfer',),
    'business_judgement': ('goal_priority', 'tradeoff', 'verification_metric'),
    'hr': ('motivation_fit', 'collaboration_example', 'availability_arrangement'),
}

# Exact, ordered matches on the frozen question payload.
MATCHERS = {
    'technical_basics': (
        ('project_contribution', lambda q: q.get('topic_id') == 'project'),
        ('basics_accuracy', lambda q: q.get('kind') in (None, 'base')
                                      and q.get('topic_id') not in (None, 'project')
                                      and not str(q['topic_id']).startswith('hr-')),
    ),
    'technical_depth': (
        # An authored depth scenario, or a generated one, carries the association; a plain
        # role-pack fundamentals question is not scenario transfer just because it is 二面.
        ('scenario_transfer', lambda q: str(q.get('topic_id') or '').startswith('depth-')),
    ),
    # Only the authored business topics carry a trusted association. An ordinary
    # technical question asked in 三面 can be published but is not business priority.
    'business_judgement': (
        ('verification_metric', lambda q: q.get('topic_id') == 'biz-metric'),
        ('tradeoff', lambda q: q.get('topic_id') == 'biz-tradeoff'),
        ('goal_priority', lambda q: q.get('topic_id') == 'biz-priority'),
    ),
    'hr': (
        ('availability_arrangement', lambda q: q.get('topic_id') == 'hr-availability'),
        ('collaboration_example', lambda q: q.get('topic_id') == 'hr-collaboration'),
        ('motivation_fit', lambda q: q.get('topic_id') == 'hr-motivation'),
    ),
}
MAX_PARENT_DEPTH = 5


def dimensions(assessment_type):
    return DIMENSIONS.get(assessment_type, ())


def _direct(assessment_type, question):
    for name, matches in MATCHERS.get(assessment_type, ()):
        try:
            if matches(question or {}):
                return name
        except (AttributeError, TypeError, KeyError):
            continue
    return None


def _generated_dimension(question, pack):
    """二面 scenario transfer needs a generated SCENARIO question tied to a JD requirement.

    A pure definition question (kind=knowledge) is not transfer even with a JD link, and a
    scenario without a requirement link has no evidence - both stay unverified.
    """
    topic = ((pack or {}).get('topics') or {}).get(question.get('topic_id')) or {}
    generated = topic.get('generated') or {}
    if generated.get('kind') != 'scenario' or not generated.get('target_requirement_id'):
        return None
    return 'scenario_transfer'


def dimension_for(assessment_type, question, history=(), pack=None):
    """The dimension a published question can support, or None when nothing maps.

    ``parent_question_id`` is the *published event id* (contracts.question_payload), so the
    history is matched on the event identity first; older rows that only carry the pack
    question id are matched second. An unresolved parent stays unknown.
    """
    direct = _direct(assessment_type, question)
    if direct is not None:
        return direct
    if assessment_type == 'technical_depth' and pack is not None:
        generated = _generated_dimension(question, pack)
        if generated is not None:
            return generated
    parent = (question or {}).get('parent_question_id')
    seen = set()
    for _ in range(MAX_PARENT_DEPTH):
        if not parent or parent in seen:
            return None
        seen.add(parent)
        found = next((item for item in history or () if item.get('id') == parent), None)
        if found is None:
            found = next((item for item in history or ()
                          if item.get('question_id') == parent), None)
        if found is None:
            return None
        inherited = _direct(assessment_type, found)
        if inherited is not None:
            return inherited
        parent = found.get('parent_question_id')
    return None


def qualifies(payload, answer_text):
    """Whether one observation supports its dimension (not merely cites something)."""
    quote = payload.get('answer_quote') or ''
    return (payload.get('label') == 'supported_in_this_answer'
            and bool(payload.get('evidence_id'))
            and not payload.get('assisted')
            and bool(quote) and quote in (answer_text or ''))


def annotate(scope, payload, question, covered=(), history=(), answer_text=''):
    """Add the stage assessment block to one observation payload; returns the dimension.

    Every qualifying observation records ``covered`` for its dimension - dedupe happens
    when the stage is summarised - so retracting one observation cannot silently remove a
    support that another observation still provides.
    """
    stage = scope.get('stage') or {}
    chosen = dimension_for(stage.get('assessment_type'), question, history,
                           pack=scope.get('pack'))
    if chosen is None:
        return None
    payload['stage_assessment'] = {
        'stage_key': stage.get('stage_key'),
        'assessment_type': stage.get('assessment_type'),
        'dimension': chosen,
        'status': ('covered' if qualifies(payload, answer_text)
                   else 'pending_verification'),
    }
    return chosen


def status(assessment_type, asked=(), supported=()):
    """Per-dimension review state: supported / asked_not_supported / not_asked."""
    asked, supported = set(asked or ()), set(supported or ())
    result = {}
    for name in dimensions(assessment_type):
        if name in supported:
            result[name] = 'supported'
        elif name in asked:
            result[name] = 'asked_not_supported'
        else:
            result[name] = 'not_asked'
    return result
