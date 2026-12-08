"""Capture a fixed real-JD suite through the normal API and Workers with a mock Planner."""

from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from interview_agent.evaluation.__main__ import write
from interview_agent.evaluation.jd_funnel import assess
from interview_agent.evaluation.real_jd import private_path
from interview_agent.evaluation.suite import sha
from interview_agent.interviews.context import FULL_SCOPE_BUDGET_BYTES, compile_interview_context
from interview_agent.interviews import jd_coverage
from test_interview_prep_planning import run_mock_plan, once as advance_prep
from test_interview_prep_repository import checkpoints, context, confirm, post, view as prep_view
from test_interview_repository import answer, process as advance_interview, view as session_view
from test_postgres import arun, pg_settings, query
from test_question_banks import imported, selected
from test_worker import worker_settings


pytestmark = [pytest.mark.postgres, pytest.mark.redis]


def interview_run(owner, session_id):
    return query(owner, 'SELECT input_payload, result FROM app.career_interview_runs WHERE session_id=%s ORDER BY session_version',
                 (session_id,))


def capture_case(client, settings, owner, temp, case, *, mode):
    jd = case['jd']
    bank = imported(client, {'schema_version': 1, 'name': case['id'], 'items': [
        {**item, 'kind': 'short_answer', 'roles': [case['role']], 'reference': ''}
        for item in case['bank']
    ]})
    goal = post(client, '/api/career-goals/', {
        'message': f"Prepare an interview for {case['direction']}", 'jd_text': jd,
        'conditions': {'direction': case['direction']},
    })
    assert goal.status_code == 202, goal.text
    goal = goal.json()
    requests = []
    prep = run_mock_plan(
        settings, owner, client, goal, temp,
        json.dumps({'rationale': 'Fixed candidate baseline', 'generated_questions': case.get('generated', [])}),
        requests=requests, role=case['role'], profile='full', use_resume=False,
        preferred_topics=case['preferred'] if mode == 'preferred' else [], question_banks=selected(bank),
    )
    assert prep['status'] == 'WAITING_FOR_USER', prep
    frozen = query(owner, 'SELECT frozen FROM app.career_interview_preparations WHERE id=%s', (prep['id'],))[0]['frozen']
    planner_view = next(json.loads(msg['content']) for msg in requests[-1]['messages'] if msg['role'] == 'tool')
    assert planner_view['jd_or_direction'] == jd
    assert confirm(client, goal, prep).status_code == 200
    assert arun(advance_prep(settings))
    opened = prep_view(client, goal, prep['id'])
    assert opened['status'] == 'SUCCEEDED', opened
    session_id = opened['session_id']
    arun(advance_interview(settings))
    session = session_view(client, goal, {'id': session_id})
    for _ in range(2):
        assert session['status'] == 'WAITING_FOR_USER', session.get('run')
        assert answer(client, goal, session, '我会先复现这个场景，再用固定输入验证假设。').status_code == 202
        arun(advance_interview(settings))
        session = session_view(client, goal, session)
    final = client.post(f"/api/career-goals/{goal['id']}/interviews/{session_id}/stop",
                        json={'expected_version': session['version']})
    assert final.status_code == 200, final.text
    session = session_view(client, goal, session)
    assert session['report'] and session['report']['questions'] == 3
    rows = interview_run(owner, session_id)
    pack = rows[0]['input_payload']['pack']
    item_links = {}
    for identity in pack['topic_order']:
        stored = pack['topics'][identity].get('bank_item') or {}
        if stored.get('origin') == 'private':
            assert stored['bank_id'] == bank['bank_id'] and stored['version'] == bank['version']
            item_links[identity] = stored['item_id']
    assert set(item_links.values()) == case['labels'].keys()
    texts = {item['question']: item['item_id'] for item in case['bank']}
    corpus_order = list(case['labels'])
    stage_topics = {item: topic for topic, item in item_links.items()}
    retrieved = [item for clause in sorted(frozen['jd_coverage'], key=jd_coverage.selection_priority)
                 for item in corpus_order if stage_topics[item] in clause['candidates']]
    displayed = []
    read = []
    for row in rows:
        projection = compile_interview_context(row['input_payload'], budget_bytes=FULL_SCOPE_BUDGET_BYTES)
        displayed.extend(item['id'] for field in ('preferred_candidates', 'suggested_topics')
                         for item in projection.get(field, ()))
        displayed.extend(topic_id for clause in projection.get('unasked_jd_requirements', ())
                         for topic_id in clause.get('topic_ids', ()))
        read.extend(identity for call in row['result']['tool_log'] if call['tool'] == 'read_topics' and call['status'] == 'ok'
                    for identity in call['topics'])
    asked = [e['payload']['topic_id'] for e in session['events'] if e['kind'] == 'question']

    def map_ids(identities):
        return list(dict.fromkeys(item_links[identity] for identity in identities if identity in item_links))

    result = {
        'case': case['id'], 'mode': mode,
        'jd_sha256': sha256(planner_view['jd_or_direction'].encode()).hexdigest(),
        'topic_to_item': item_links,
        'stages': {'retrieved': retrieved, 'planner_seen': [texts[text] for text in planner_view['existing_questions'] if text in texts],
                   'frozen': list(item_links.values()), 'displayed': map_ids(displayed),
                   'read': map_ids(read), 'asked': map_ids(asked)},
        'session': {key: session[key] for key in ('id', 'events', 'report')},
    }
    assess(case, result)
    return result


def test_capture_real_jd_funnel(context, worker_settings, pg_settings, project_root, tmp_path, monkeypatch):
    manifest_env = os.environ.get('PY_INTERVIEW_JD_FUNNEL_MANIFEST')
    if not manifest_env:
        pytest.skip('Explicit local JD suite required for capture')
    private = project_root / '.private'
    manifest = private_path(private, Path(manifest_env).resolve())
    output = private_path(private, Path(os.environ['PY_INTERVIEW_JD_FUNNEL_CAPTURE']).resolve())
    assert not output.exists()
    client, _, _uid = context
    cases = json.loads(manifest.read_bytes())['cases']
    runs = [capture_case(client, worker_settings, pg_settings[1], tmp_path, case, mode=mode)
            for case in cases for mode in ('general', 'preferred')]
    # One diagnostic arm on the development set. An exact framework name in
    # its own title can count as a strong match even without a second word.
    baseline = jd_coverage._is_core
    for case in cases:
        if not (term := case.get('diagnostic_exact_title_term')):
            continue
        with monkeypatch.context() as patch:
            patch.setattr(jd_coverage, '_is_core',
                          lambda common, title: (term in common and term in title) or baseline(common, title))
            runs.append(capture_case(client, worker_settings, pg_settings[1], tmp_path, case, mode='exact-title'))
    output.mkdir(parents=True)
    receipt = output / 'receipts.json'
    write(receipt, {'runs': runs})
    write(output / 'suite.json', {name: {'path': file.relative_to(private).as_posix(), 'sha256': sha(file)}
                                 for name, file in (('manifest', manifest), ('receipts', receipt))})
