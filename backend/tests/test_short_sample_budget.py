"""Section 2/3: the exact short samples, executed with the scripted stack.

Same entry as the live request (real-JD goal, one process, staged answers), but free.
Cumulative interview model requests per stage are compared with the worst-case formula.
Job A is 1/2/1/1 with HR, job B (holdout) is 1/2/1 without.
"""
import json
from pathlib import Path
from uuid import uuid4

import pytest

from test_multistage import by_key, open_session, two_accounts  # noqa: F401  (fixture)
from test_multistage_arms import advance
from test_postgres import pg_settings, query  # noqa: F401  (fixture)
from test_worker import worker_settings  # noqa: F401  (fixture)
from test_full_sequence_natural_end import ANSWERS

pytestmark = [pytest.mark.postgres, pytest.mark.redis]
ROOT = Path(__file__).resolve().parents[2]
CASES = [
    ('job-a', 'real-a-agent-dev.txt', 'ai-application', {'tech-1': 1, 'tech-2': 2, 'tech-3': 1, 'hr': 1},
     True, {'tech-1': 13, 'tech-2': 31, 'tech-3': 44, 'hr': 57}),
    ('job-b', 'real-b-ai-app-java.txt', 'java-backend', {'tech-1': 1, 'tech-2': 2, 'tech-3': 1},
     False, {'tech-1': 13, 'tech-2': 31, 'tech-3': 44}),
]


@pytest.mark.parametrize('case,jd_name,role,sample,include_hr,worst', CASES,
                         ids=[item[0] for item in CASES])
def test_the_short_sample_runs_inside_the_formula(case, jd_name, role, sample, include_hr, worst,
                                                 two_accounts, worker_settings, pg_settings):  # noqa: F811
    jd = (ROOT / 'fixtures/evaluation/real-jobs' / jd_name).read_text(encoding='utf-8')
    client = two_accounts[0]
    goal = client.post('/api/career-goals/',
                       json={'message': '准备开发岗', 'jd_text': jd,
                             'conditions': {'direction': 'AI应用开发' if role == 'ai-application' else 'Java后端'}},
                       headers={'Idempotency-Key': uuid4().hex}).json()
    process = client.post(f"/api/career-goals/{goal['id']}/interview-processes",
                          json={'expected_version': goal['version'], **({'include_hr': True} if include_hr else {})},
                          headers={'Idempotency-Key': uuid4().hex}).json()
    rows, cumulative = [], 0
    for key, answers in sample.items():
        prep = open_session(client, goal, worker_settings, by_key(process, key)['id'],
                            process_id=process['id'], profile='full', role=role)
        advance = __import__('test_multistage_arms').advance
        advance(worker_settings, prep['session_id'])
        path = f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}"
        for _ in range(answers):
            session = client.get(path).json()
            if session['status'] != 'WAITING_FOR_USER':
                break
            asked = [event for event in session['events'] if event['kind'] == 'question'][-1]
            text = ANSWERS.get(str(asked['payload'].get('topic_id') or ''))
            assert text, asked['payload']
            answered = client.post(path + '/answers',
                                   json={'expected_version': session['version'],
                                         'question_id': asked['id'], 'text': text},
                                   headers={'Idempotency-Key': uuid4().hex})
            assert answered.status_code == 202, answered.text
            advance(worker_settings, prep['session_id'])
        final = client.get(path).json()
        used = query(pg_settings[1], 'SELECT coalesce(sum(model_requests),0) AS n '
                                     'FROM app.career_interview_runs WHERE session_id=%s',
                     (prep['session_id'],))[0]['n']
        cumulative += int(used)
        rows.append({'stage': key, 'answers': answers, 'interview_requests': int(used),
                     'cumulative_actual': cumulative, 'cumulative_worst': worst[key],
                     'within_formula': cumulative <= worst[key],
                     'status': final['status'],
                     'stop_reason': (final.get('report') or {}).get('stop_reason')})
        assert cumulative <= worst[key], rows[-1]
        if final['status'] == 'WAITING_FOR_USER':
            client.post(path + '/stop', json={'expected_version': final['version']},
                        headers={'Idempotency-Key': uuid4().hex})
    out = ROOT / 'test-results'
    out.mkdir(exist_ok=True)
    (out / f'short-sample-budget-{case}.json').write_text(
        json.dumps({'schema': 'short-sample-budget-v1', 'case': case, 'sample': sample,
                    'worst_case_total': worst[list(sample)[-1]], 'rows': rows},
                   ensure_ascii=False, indent=2), encoding='utf-8')
    assert [row['stage'] for row in rows] == list(sample)
