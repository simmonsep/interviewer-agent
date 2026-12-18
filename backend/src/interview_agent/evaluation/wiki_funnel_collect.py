"""Collect the eight funnel nodes from stored multi-stage rows (E2-A2, read only).

One case per (session, topic) lineage. The furthest node a topic reached is derived
from stored state only:

- published question event -> L7, and L8 when the event carries a resolvable
  source pointer (pack version, wiki version ids or an experience reference);
- read by the model (the run's ``read_topics`` tool log) -> L6;
- admitted for this stage -> L3;
- otherwise the topic stayed in the authorized corpus -> L1.

A stop is attributed with a reason: a non-admitted topic is EXPECTED_FILTER, an
admitted but unpublished one is CAPACITY_LIMIT, a published one without a source
pointer is TRACE_LOSS. Unknown states are deliberately left as UNEXPLAINED_DROP.
"""
from interview_agent.interviews.candidates import allowed_candidate_ids


def _read_topics(runs):
    consumed = set()
    for run in runs:
        for entry in (run.get('result') or {}).get('tool_log') or ():
            if entry.get('tool') == 'read_topics' and entry.get('status') == 'ok':
                consumed.update(entry.get('topics') or ())
    return consumed


def _traceable(payload):
    return bool(payload.get('pack_version')
                or payload.get('wiki')
                or payload.get('wiki_version_ids')
                or payload.get('experience_reference')
                or payload.get('public_reference'))


def collect(process_id, sessions, runs_by_session, questions_by_session=None):
    """Funnel events for one process.

    ``sessions`` are the stored interview rows (dict rows: id, input_payload, status)
    and ``runs_by_session`` maps a session id to its run rows (dict rows with result).
    """
    events = []
    for session in sessions:
        payload = session['input_payload']
        stage = (payload.get('stage') or {}).get('stage_key') or 'unknown'
        topics = (payload.get('pack') or {}).get('topics') or {}
        allowed = set(allowed_candidate_ids(payload)) if payload.get('stage') else set()
        session_key = str(session['id'])
        consumed = _read_topics(runs_by_session.get(session_key) or ())
        published = dict(questions_by_session.get(session_key) or {})
        for topic in sorted(topics):
            if topic in published:
                node = 'L8_traceable' if _traceable(published[topic]) else 'L7_published'
                reason = None if node == 'L8_traceable' else 'TRACE_LOSS'
            elif topic in consumed:
                node, reason = 'L6_consumed', 'CAPACITY_LIMIT'
            elif topic in allowed:
                node, reason = 'L3_admitted', 'CAPACITY_LIMIT'
            else:
                node, reason = 'L1_authorized', 'EXPECTED_FILTER'
            events.append({'run_id': str(session['id']), 'process_id': str(process_id),
                           'stage': stage, 'candidate_id': topic, 'topic_id': topic,
                           'node': node, 'loss_reason': reason,
                           'relevant': topic in allowed})
    return events
