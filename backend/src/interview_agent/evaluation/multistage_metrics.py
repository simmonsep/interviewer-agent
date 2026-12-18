"""Deterministic metrics for the multi-stage comparison arms (no model).

These are the mechanism metrics the experiment plan asks to fix before any quality
claim: JD coverage, duplicate questions, evidence grounding, stage fit and whether
the planner received handoff entries. They are pure functions over the stored plan,
events and report, so every arm is scored the same way and a low number can be
checked against the underlying rows.

Quality (did the question actually test the right thing) is NOT measured here - it
needs a human or a calibrated judge and is reported separately.
"""


def _questions(events):
    return [event for event in events or () if event.get('kind') == 'question']


def jd_coverage(report):
    """Asked core requirements over the core requirements the plan recognized."""
    rows = (report or {}).get('jd_coverage') or []
    core = [row for row in rows if row.get('importance') == 'core']
    asked = sum(1 for row in core if (row.get('asked_count') or 0) > 0)
    return {'core_asked': asked, 'core_total': len(core),
            'jd_rate': round(asked / len(core), 3) if core else None}


def duplicate_questions(events):
    """How many question events repeat an already asked question id."""
    ids = [event['payload'].get('question_id') for event in _questions(events)
           if event.get('payload', {}).get('question_id')]
    return {'questions': len(ids), 'unique': len(set(ids)), 'repeats': len(ids) - len(set(ids))}


def evidence_grounding(report):
    """Observations that cite stored evidence over all observations."""
    observations = (report or {}).get('observations') or []
    cited = [item for item in observations if item.get('evidence_id')]
    return {'observations': len(observations), 'cited': len(cited),
            'grounding_rate': round(len(cited) / len(observations), 3) if observations else None}


def stage_fit(plan, assessment_type):
    """Topics planned for a stage, split by whether they belong to that stage's focus."""
    topics = list((plan or {}).get('focus_topic_ids') or [])
    hr = [topic for topic in topics if topic.startswith('hr-')]
    technical = [topic for topic in topics if not topic.startswith('hr-')]
    if assessment_type == 'hr':
        # HR must not be a technical quiz.
        return {'hr_topics': len(hr), 'technical_topics': len(technical),
                'ok': not technical}
    return {'hr_topics': len(hr), 'technical_topics': len(technical),
            'ok': not hr}


def handoff_entries(plan):
    """Bounded prior-stage entries the planner actually received."""
    return {'entries': len((plan or {}).get('stage_handoff') or [])}


def summarize(rows):
    """Aggregate arm rows: per metric, the mean over rows that report it."""
    result = {}
    for row in rows or ():
        for key, value in (row.get('metrics') or {}).items():
            if isinstance(value, (int, float)):
                result.setdefault(key, []).append(value)
    return {key: {'n': len(values), 'mean': round(sum(values) / len(values), 3)}
            for key, values in result.items()}
