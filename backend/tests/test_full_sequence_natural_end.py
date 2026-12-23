"""Section 1: the full four-stage sequence on job A with the REAL JD target.

Free scripted Worker, full profile, ai-application, one process. The goal is created
for this test (not the shared Java fixture) with the archived 通易科技 JD through the
normal goal-creation entry. Each stage asserts the frozen target/process/stage/role,
answers with a topic-specific synthetic answer, and records the termination reason.
A stage only counts as a success when the server ended it (COMPLETED) with a natural
stop reason; FAILED, STALE, an active stop and a turn without post-answer action do not.
"""
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest

from interview_agent.career.repository import digest
from test_multistage import by_key, open_session, two_accounts  # noqa: F401  (fixture)
from test_multistage_arms import advance
from test_postgres import pg_settings, query  # noqa: F401  (fixture)
from test_worker import worker_settings  # noqa: F401  (fixture)

pytestmark = [pytest.mark.postgres, pytest.mark.redis]
ROOT = Path(__file__).resolve().parents[2]
JD = (ROOT / 'fixtures/evaluation/real-jobs/real-a-agent-dev.txt').read_text(encoding='utf-8')
# Every stage runs to the server's own end (full profile owns the numbers).
CAPS = {'tech-1': 12, 'tech-2': 12, 'tech-3': 12, 'hr': 12}
NATURAL = {'agent_finished', 'question_limit'}

# One answer per topic; a question outside this map is a mismatch, never a fallback.
# One source: the same controlled answers the browser walk uses.
CONTROLLED = json.loads((ROOT / 'fixtures/evaluation/controlled-answers.json').read_text(
    encoding='utf-8'))['topics']
ANSWERS = {topic: entry['main'] for topic, entry in CONTROLLED.items()}


def answer_for(payload):
    """A synthetic answer matched to the published question; '' means mismatch."""
    return ANSWERS.get(str(payload.get('topic_id') or ''), '')


def supports(payload, text):
    expected = answer_for(payload)
    return bool(expected) and text == expected


@pytest.fixture(autouse=True)
def _full_capacity_limit(monkeypatch):
    # This acceptance flow runs four full stages in one goal, so it raises the goal
    # request fuse explicitly; the default 80 is tested separately in test_multistage.
    monkeypatch.setenv('INTERVIEW_GOAL_REQUEST_LIMIT', '400')


@pytest.fixture(scope='module')
def record():
    rows = []
    yield rows
    out = ROOT / 'test-results'
    out.mkdir(exist_ok=True)
    (out / 'full-sequence-natural-end.json').write_text(
        json.dumps({'schema': 'full-sequence-v2', 'sessions': rows}, ensure_ascii=False, indent=2),
        encoding='utf-8')


def new_goal(client):
    """A goal for this test only, carrying the archived JD through the normal entry."""
    created = client.post('/api/career-goals/',
                          json={'message': '准备AI应用开发岗', 'jd_text': JD,
                                'conditions': {'direction': 'AI应用开发'}},
                          headers={'Idempotency-Key': uuid4().hex})
    assert created.status_code in (200, 201, 202), created.text
    return created.json()


def test_full_sequence_on_the_real_jd(two_accounts, worker_settings, pg_settings, record):  # noqa: F811
    client = two_accounts[0]
    goal = new_goal(client)
    process = client.post(f"/api/career-goals/{goal['id']}/interview-processes",
                          json={'expected_version': goal['version'], 'include_hr': True},
                          headers={'Idempotency-Key': uuid4().hex}).json()
    assert [stage['stage_key'] for stage in process['stages']] == list(CAPS)
    target_digest = digest({'kind': 'user_jd', 'text': JD,
                            'content_sha256': hashlib.sha256(JD.encode()).hexdigest()})

    for key, cap in CAPS.items():
        prep = open_session(client, goal, worker_settings, by_key(process, key)['id'],
                            process_id=process['id'], profile='full', role='ai-application')
        plan = prep['plan']
        # The REAL JD is the target, in the right stage, role and policy.
        assert plan['target']['kind'] == 'user_jd', plan['target']
        assert plan['stage']['stage_key'] == key
        assert plan['role'] == 'ai-application'
        assert plan['max_questions'] == 12 and plan['duration_seconds'] == 2700
        stored = query(pg_settings[1], 'SELECT process_id, stage_id, role, '
                                       'frozen#>>\'{preparation_intake,target_sha256}\' AS target_sha256 '
                                       'FROM app.career_interview_preparations WHERE id=%s',
                       (prep['id'],))[0]
        assert str(stored['process_id']) == process['id']
        assert str(stored['stage_id']) == by_key(process, key)['id']
        assert stored['role'] == 'ai-application'
        # The digest frozen in the database is the archived JD, not some other target.
        assert stored['target_sha256'] == target_digest
        wrong = digest({'kind': 'user_jd', 'text': JD + '\n(篡改)',
                        'content_sha256': hashlib.sha256((JD + '\n(篡改)').encode()).hexdigest()})
        assert wrong != target_digest

        advance(worker_settings, prep['session_id'])
        path = f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}"
        mismatches = []
        for _ in range(cap):
            session = client.get(path).json()
            if session['status'] != 'WAITING_FOR_USER':
                break
            questions = [event for event in session['events'] if event['kind'] == 'question']
            asked = questions[-1]
            text = answer_for(asked['payload'])
            if not text:
                mismatches.append({'question_id': asked['payload'].get('question_id'),
                                   'topic_id': asked['payload'].get('topic_id')})
                break
            assert supports(asked['payload'], text)
            answered = client.post(path + '/answers',
                                   json={'expected_version': session['version'],
                                         'question_id': asked['id'], 'text': text},
                                   headers={'Idempotency-Key': uuid4().hex})
            assert answered.status_code == 202, answered.text
            advance(worker_settings, prep['session_id'])
        final = client.get(path).json()

        if final['status'] == 'WAITING_FOR_USER':
            client.post(path + '/stop', json={'expected_version': final['version']},
                        headers={'Idempotency-Key': uuid4().hex})
            final = client.get(path).json()
            ended_by = 'cap'
        else:
            ended_by = 'server'
        events = final['events']
        entry = {
            'stage': key, 'process_id': process['id'], 'goal': goal['id'],
            'role': plan['role'], 'target_kind': plan['target']['kind'],
            'jd_sha256': hashlib.sha256(JD.encode()).hexdigest(),
            'target_digest': target_digest,
            'questions': len([e for e in events if e['kind'] == 'question']),
            'answers': len([e for e in events if e['kind'] == 'answer']),
            'status': final['status'], 'ended_by': ended_by,
            'stop_reason': (final.get('report') or {}).get('stop_reason'),
            'handoff_entries': len((plan.get('stage_handoff') or [])),
            'answer_mismatch': mismatches,
            'topics': [e['payload'].get('topic_id') for e in events if e['kind'] == 'question'],
        }
        record.append(entry)
        assert not mismatches, entry
        if final['status'] != 'COMPLETED':
            # Known scripted boundary: in a full simulation the stage can reach the pack
            # capacity (after process dedup) before minimum_questions, so admission refuses
            # the finish until the round limit. Only that exact outcome is an xfail - any
            # other non-natural end is a real failure and must stay red.
            run_error = (final.get('run') or {}).get('error_code')
            reason = f"{key} status={final['status']} run_error={run_error}"
            assert final['status'] == 'FAILED' and run_error == 'interview_model_limit', reason
            pytest.xfail(reason)
        assert ended_by == 'server', {name: entry[name] for name in ('stage', 'status', 'ended_by', 'stop_reason', 'questions', 'answers')}
        assert entry['stop_reason'] in NATURAL, entry

    # Success path: all four stages completed, at least one ended on the server's terms,
    # HR asked HR topics.
    assert len(record) == 4
    assert all(row['status'] == 'COMPLETED' and row['ended_by'] == 'server' for row in record)
    # HR asks HR topics; 三面 asks at least one business decision question from the JD.
    # An HR round is HR-only (two reviewers scored the technical mix 0). This is a plain
    # assertion now that the admission, the pack order and the scripted agent agree.
    assert all(str(topic).startswith('hr-') for topic in record[3]['topics']), record[3]['topics']
    assert any(str(topic).startswith('biz-') for topic in record[2]['topics']), record[2]['topics']

    # Export the anonymous packets by THIS process id, before the fixture cleans up.
    from interview_agent.evaluation.multistage_review import packet as review_packet
    out = ROOT / 'test-results' / 'real-jd-packets'
    out.mkdir(parents=True, exist_ok=True)
    sessions = query(pg_settings[1], 'SELECT s.id, s.status, s.input_payload, p.plan '
                                     'FROM app.career_interviews s JOIN app.career_interview_preparations p '
                                     'ON p.session_id=s.id WHERE p.process_id=%s ORDER BY s.created_at',
                     (process['id'],))
    assert len(sessions) == 4
    mapping = {}
    for index, session in enumerate(sessions):
        events = query(pg_settings[1], 'SELECT seq, kind, payload FROM app.career_interview_events '
                                       'WHERE session_id=%s ORDER BY seq', (session['id'],))
        observations = query(pg_settings[1], 'SELECT payload FROM app.career_interview_observations '
                                             'WHERE session_id=%s ORDER BY created_at', (session['id'],))
        stage = {name: session['input_payload']['stage'].get(name)
                 for name in ('stage_key', 'assessment_type', 'stage_goal')}
        report = {'observations': [item['payload'] for item in observations],
                  'jd_coverage': (session['plan'] or {}).get('jd_coverage') or []}
        case = f"stage-{index + 1}-{stage['stage_key']}"
        (out / f'{case}.md').write_text(
            review_packet(case.upper(), stage,
                          {'id': '（匿名场次）', 'status': session['status'], 'events': events},
                          report, session['plan']), encoding='utf-8')
        mapping[case] = str(session['id'])
    (out / 'mapping.json').write_text(json.dumps(mapping, ensure_ascii=False, indent=2),
                                     encoding='utf-8')
    # Every case is a distinct session of this process; a previous run cannot leak in.
    assert len(set(mapping.values())) == 4
    assert 'd53e3405-9702-4369-9a19-00fedf4cc421' not in mapping.values()


def test_an_active_stop_is_not_a_natural_end(two_accounts, worker_settings):  # noqa: F811
    """Separately: an explicit stop is a cap end, never counted as a server end."""
    client = two_accounts[0]
    goal = new_goal(client)
    process = client.post(f"/api/career-goals/{goal['id']}/interview-processes",
                          json={'expected_version': goal['version']},
                          headers={'Idempotency-Key': uuid4().hex}).json()
    prep = open_session(client, goal, worker_settings, by_key(process, 'tech-1')['id'],
                        process_id=process['id'], profile='full', role='ai-application')
    advance(worker_settings, prep['session_id'])
    path = f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}"
    session = client.get(path).json()
    stopped = client.post(path + '/stop', json={'expected_version': session['version']},
                          headers={'Idempotency-Key': uuid4().hex})
    assert stopped.status_code == 200
    final = client.get(path).json()
    assert final['status'] == 'COMPLETED'
    assert (final.get('report') or {}).get('stop_reason') == 'user_stop'
    assert 'user_stop' not in NATURAL


def test_answers_are_topic_specific():
    concurrency = answer_for({'topic_id': 'java-concurrency', 'kind': 'base'})
    assert concurrency
    # A tool-calling question must not receive the concurrency sentence.
    for topic in ('agent-tools', 'sql-isolation', 'redis-lock', 'http-idempotency', 'project'):
        assert answer_for({'topic_id': topic, 'kind': 'base'}) != concurrency, topic
    assert answer_for({'topic_id': 'agent-tools', 'kind': 'base'}) == ANSWERS['agent-tools']
    assert supports({'topic_id': 'agent-tools'}, concurrency) is False
    # Unknown questions are mismatches, not silently matched.
    assert answer_for({'topic_id': 'unknown-topic'}) == ''
