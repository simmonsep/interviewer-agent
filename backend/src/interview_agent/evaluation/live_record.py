"""One normalized record per live answer, with the evidence a reviewer needs.

The previous packets carried only an evidence id, so the review could not check
"fact reliability / handoff value / JD coverage / cost" and marked them NA. This
module assembles the fields the development plan asks for (§6.1):

- process, stage, session, operation, policy version;
- per observation: answer quote, evidence quote, source id, retraction state;
- business fact ids with an explicit label (public fact / inference / simulated);
- handoff reference ids and the prior summary/answer they came from
  (continuous only - an independent stage always exports an empty list);
- JD requirement ids with the coverage denominator (core/bonus, asked/planned);
- the session ledger summary (HTTP attempts, cost, usage state, stop reason).

No account email, private mapping or credential is included. Row access is
tolerant of tuple and dict cursors so the same function runs in the exporter and
in the tests.
"""

SCHEMA = 'live-record-v2'
SIMULATED_LABEL = '模拟条件'
INFERENCE_LABEL = '合理推断'
PUBLIC_LABEL = '公开事实'
DEPARTMENT_LABEL = '公开事实（部门）'
JOB_TEXT_LABEL = '岗位原文'


def _fact_label(fact):
    if fact.get('source_kind') == 'job_snapshot':
        return JOB_TEXT_LABEL
    return DEPARTMENT_LABEL if fact.get('scope') == 'department' else PUBLIC_LABEL


def _field(row, name, index=0):
    if isinstance(row, dict):
        return row.get(name)
    try:
        return row[index]
    except (IndexError, TypeError):
        return None


def observation_records(observations, answer_id):
    """The observations of one answer with their quotes and retraction state."""
    result = []
    for row in observations or ():
        identity = _field(row, 'answer_id', 1)
        payload = _field(row, 'payload', 2) or {}
        if identity != answer_id or not isinstance(payload, dict):
            continue
        source = payload.get('evidence_source') or {}
        result.append({
            'label': payload.get('label'),
            'answer_quote': payload.get('answer_quote'),
            'evidence_quote': payload.get('evidence_quote'),
            'evidence_id': payload.get('evidence_id'),
            'source_id': source.get('id'),
            # A correction row means retracted: kept for the record, never counted.
            'retracted': bool(_field(row, 'correction', 3)),
            'assisted': bool(payload.get('assisted')),
        })
    return result


def _fact_kind(fact):
    """JD-origin facts and verified external-profile facts are different things.

    A verified business fact always has a source row; the frozen JD fact has none.
    Old frozen profiles did not store ``source_kind``, so the row id is the fallback.
    """
    if fact.get('source_kind') == 'job_snapshot':
        return 'jd'
    if fact.get('source_row_id'):
        return 'external'
    return 'jd' if fact.get('source_kind') is None else 'external'


def business_facts(profile, withdrawn=()):
    """Fact ids of the frozen business profile, each with what kind it is.

    ``kind`` separates the JD text (every arm has it), external profile facts
    (only arms with a verified source), inferences and simulated conditions - the
    last two are not facts, so a count of facts can never be inflated by them.
    """
    gone = set(withdrawn or ())
    items = []
    for fact in (profile or {}).get('facts') or ():
        items.append({'id': fact.get('id'), 'label': _fact_label(fact),
                      'kind': _fact_kind(fact),
                      'scope': fact.get('scope'), 'source_row_id': fact.get('source_row_id'),
                      'source_url': fact.get('source_url'),
                      # A fact whose source was withdrawn is history, not current evidence.
                      'retracted': bool(fact.get('source_row_id')) and fact['source_row_id'] in gone})
    for inference in (profile or {}).get('inferences') or ():
        items.append({'id': inference.get('statement') if isinstance(inference, dict) else inference,
                      'label': INFERENCE_LABEL, 'kind': 'inference',
                      'basis': inference.get('basis') if isinstance(inference, dict) else None})
    for simulated in (profile or {}).get('simulated') or ():
        # The frozen profile keeps simulated conditions as short strings.
        items.append({'id': simulated.get('statement') if isinstance(simulated, dict) else simulated,
                      'label': SIMULATED_LABEL, 'kind': 'simulated',
                      'basis': simulated.get('basis') if isinstance(simulated, dict) else None})
    return items


def fact_counts(items):
    """Count by kind: jd / external / inference / simulated (missing kinds are 0)."""
    counts = {'jd': 0, 'external': 0, 'inference': 0, 'simulated': 0}
    for item in items or ():
        kind = item.get('kind')
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def handoff_records(prior):
    """Prior-stage entries the planner/session received (empty when isolated)."""
    return [{'id': item.get('id'), 'summary': item.get('summary'),
             'answer_quote': item.get('answer_quote'), 'topic_id': item.get('topic_id')}
            for item in prior or ()]


def jd_summary(plan, target_text=None, topics=None):
    """JD requirement ids and the coverage denominator.

    Under ``profile=quick`` the plan has no coverage projection, so the requirement
    list is extracted read-only from the target text as an evaluation denominator
    (no extra model call). ``source`` says which one produced the ids.
    """
    rows = (plan or {}).get('jd_coverage') or []
    if not rows and target_text and topics:
        from interview_agent.interviews.jd_coverage import requirements
        extracted = requirements(target_text, topics)
        return {
            'requirement_ids': [row.get('id') for row in extracted],
            'core_total': sum(1 for row in extracted if row.get('importance') == 'core'),
            'core_asked': 0,
            'all_total': len(extracted),
            'planned_sources': 0,
            'source': 'static_extraction',
        }
    core = [row for row in rows if row.get('importance') == 'core']
    return {
        'requirement_ids': [row.get('id') for row in rows],
        'core_total': len(core),
        'core_asked': sum(1 for row in core if (row.get('asked_count') or 0) > 0),
        'all_total': len(rows),
        'planned_sources': sum(1 for row in rows if row.get('planned_sources')),
        'source': 'plan',
    }


def ledger_summary(calls):
    """HTTP attempts, accounted cost and usage state for one session's calls."""
    rows = list(calls or ())
    states = sorted({_field(row, 'state', 1) for row in rows if _field(row, 'state', 1)})
    return {
        'http_attempts': len(rows),
        'cost_nano': sum(int(_field(row, 'accounted_nano', 2) or 0) for row in rows),
        'usage_status': 'known' if rows and states == ['KNOWN'] else (
            'unknown' if 'UNKNOWN' in states else ('reserved' if rows else 'none')),
    }
