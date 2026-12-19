"""BossHunter loopback import -> PositionSnapshot -> brief/selection -> scripted stages."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest

from interview_agent.career.research_repository import ResearchRepository
from interview_agent.career.research_worker import worker_for
from interview_agent.worker.queue import OutboxDispatcher
from test_postgres import arun, client_for, pg_settings, query, signup
from test_worker import resources, worker_settings  # noqa: F401  (pytest fixture)

pytestmark = [pytest.mark.postgres, pytest.mark.redis]

JOBS = {'data': {'total': 2, 'items': [
    {'id': 'job-1', 'title': '数据平台实习', 'company': '合成数据公司',
     'cities': ['上海'], 'description': '构建流批一体数据平台，Kafka 与 Outbox。',
     'requirements': '熟悉 SQL、Python 与幂等消费。'},
    {'id': 'job-2', 'title': 'Agent 开发实习', 'company': '合成智能公司',
     'cities': ['北京'], 'jd': 'Agent 工具链与 RAG 检索。'}]}}


class MockBossHunter(BaseHTTPRequestHandler):
    requests = []

    def _send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        type(self).requests.append(('GET', self.path))
        if self.path.startswith('/health'):
            self._send(200, {'status': 'ok', 'version': 'mock-0.1'})
        elif self.path.startswith('/api/jobs'):
            self._send(200, JOBS)
        else:
            self._send(404, {'detail': 'not found'})

    def do_POST(self):
        type(self).requests.append(('POST', self.path))
        self._send(405, {'detail': 'read only'})

    def log_message(self, *args):
        pass


@pytest.fixture
def bosshunter_server():
    MockBossHunter.requests = []
    server = ThreadingHTTPServer(('127.0.0.1', 0), MockBossHunter)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', MockBossHunter.requests
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def policy_file(tmp_path, monkeypatch):
    path = tmp_path / 'agent-policy.json'
    monkeypatch.setenv('INTERVIEW_AGENT_POLICY_PATH', str(path))
    return path


@pytest.fixture
def account(pg_settings):
    with client_for(pg_settings[0]) as client:
        client.headers['Origin'] = pg_settings[0].origin
        user = signup(client)['user']['id']
        yield client, user
    query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (user,))


def enable(client, base_url):
    assert client.put('/api/runtime/connectors/bosshunter-local',
                      json={'enabled': True}).status_code == 200
    saved = client.put('/api/runtime/connectors/bosshunter/settings',
                       json={'base_url': base_url})
    assert saved.status_code == 200, saved.text
    return saved


def goal_for(client, jd_text):
    response = client.post('/api/career-goals/', headers={'Idempotency-Key': uuid4().hex},
                           json={'message': '找数据平台实习', 'jd_text': jd_text,
                                 'conditions': {'direction': '数据平台', 'cities': ['上海'],
                                                'city_policy': 'required'}})
    assert response.status_code == 202, response.text
    return response.json()


def enqueue(client, goal, **body):
    return client.post(f"/api/career-goals/{goal['id']}/research",
                       headers={'Idempotency-Key': uuid4().hex},
                       json={'expected_version': goal['version'], 'kind': 'bosshunter',
                             'source_id': 'bosshunter-local', 'limit': 2, **body})


async def process(settings, run_id):
    """Drain the shared research stream until this run reaches a terminal state."""
    async with resources(settings) as (old, queue):
        repo = ResearchRepository(old.pool)
        await OutboxDispatcher(repo, queue).dispatch()
        for _ in range(4):
            await worker_for(repo, queue, provider='scripted').once()
            async with old.pool.connection() as conn:
                row = await (await conn.execute(
                    'SELECT status FROM app.career_research_runs WHERE id=%s', (run_id,))).fetchone()
            if row['status'] != 'PENDING':
                return row['status']
        return row['status']


def view(client, goal):
    return client.get(f"/api/career-goals/{goal['id']}/jobs").json()


def test_the_loopback_import_reaches_a_snapshot_brief_and_scripted_stages(
        account, bosshunter_server, worker_settings, pg_settings, policy_file):  # noqa: F811
    client, user = account
    base_url, requests = bosshunter_server
    jd_text = '数据平台实习：Kafka、Outbox、SQL。'
    goal = goal_for(client, jd_text)

    disabled = enqueue(client, goal)
    assert disabled.status_code == 409 and disabled.json()['code'] == 'connector_disabled'
    enable(client, base_url)

    first = enqueue(client, goal)
    assert first.status_code == 202, first.text
    assert arun(process(worker_settings, first.json()['run_id'])) == 'SUCCEEDED'
    listing = view(client, goal)
    assert listing['runs'][0]['status'] == 'SUCCEEDED', listing['runs'][0].get('error_code')
    assert listing['runs'][0]['result']['readable'] == 2
    assert listing['runs'][0]['result']['included'] == 1
    items = listing['items']
    assert {item['source_id'] for item in items} == {'bosshunter-local'}
    by_source = {item['source_job_id']: item for item in items}
    assert by_source['job-1']['payload']['title'] == '数据平台实习'
    assert by_source['job-1']['payload']['company'] == '合成数据公司'
    assert by_source['job-1']['city_check'] == 'match' and by_source['job-1']['included'] is True
    assert by_source['job-2']['city_check'] == 'conflict' and by_source['job-2']['included'] is False
    assert all(method == 'GET' for method, _ in requests)

    # The same content is deduplicated: one position and one snapshot per source job,
    # even after a second read of the same mock payload.
    second = enqueue(client, goal)
    assert second.status_code == 202
    assert arun(process(worker_settings, second.json()['run_id'])) == 'SUCCEEDED'
    positions = query(pg_settings[1], 'SELECT id FROM app.career_positions WHERE goal_id=%s',
                      (goal['id'],))
    snapshots = query(pg_settings[1], 'SELECT id FROM app.career_job_snapshots WHERE goal_id=%s',
                      (goal['id'],))
    observations = query(pg_settings[1],
                         'SELECT count(*) AS n FROM app.career_job_observations o '
                         'JOIN app.career_research_runs r ON r.id=o.run_id WHERE r.goal_id=%s',
                         (goal['id'],))[0]['n']
    assert len(positions) == 2 and len(snapshots) == 2 and observations == 4

    selected = client.post(f"/api/career-goals/{goal['id']}/selection",
                           json={'expected_version': goal['version'],
                                 'run_id': by_source['job-1']['run_id'],
                                 'snapshot_id': by_source['job-1']['snapshot_id'],
                                 'acknowledge_unknown': True})
    assert selected.status_code == 200, selected.text
    assert selected.json()['selected']['snapshot_id'] == by_source['job-1']['snapshot_id']

    from test_multistage import by_key, open_session, stop
    from test_multistage_arms import advance
    version = client.get(f"/api/career-goals/{goal['id']}").json()['version']
    process_row = client.post(f"/api/career-goals/{goal['id']}/interview-processes",
                              json={'expected_version': version},
                              headers={'Idempotency-Key': uuid4().hex}).json()
    assert 'stages' in process_row, process_row
    for stage_key in ('tech-1', 'tech-2'):
        prep = open_session(client, goal, worker_settings,
                            by_key(process_row, stage_key)['id'], process_id=process_row['id'])
        advance(worker_settings, prep['session_id'])
        session = client.get(f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}").json()
        asked = [event for event in session['events'] if event['kind'] == 'question'][-1]
        answered = client.post(
            f"/api/career-goals/{goal['id']}/interviews/{prep['session_id']}/answers",
            json={'expected_version': session['version'], 'question_id': asked['id'],
                  'text': '我会先说明背景，再给出验证方式与取舍。'},
            headers={'Idempotency-Key': uuid4().hex})
        assert answered.status_code == 202, answered.text
        advance(worker_settings, prep['session_id'])
        stop(client, goal, prep['session_id'])

    with client_for(pg_settings[0]) as other:
        other.headers['Origin'] = pg_settings[0].origin
        stranger = signup(other)['user']['id']
        assert other.get(f"/api/career-goals/{goal['id']}/jobs").status_code == 404
        assert other.post(f"/api/career-goals/{goal['id']}/research",
                          headers={'Idempotency-Key': uuid4().hex},
                          json={'expected_version': goal['version'], 'kind': 'bosshunter',
                                'source_id': 'bosshunter-local', 'limit': 1}).status_code == 404
    query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (stranger,))
