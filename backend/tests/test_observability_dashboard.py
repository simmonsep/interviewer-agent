"""v1.0-1A: prompt registry, redaction, OTLP guard, trace waterfall and usage aggregation."""
import json
from pathlib import Path
from uuid import uuid4

import pytest

from interview_agent import observability
from interview_agent.prompts.registry import describe, fingerprint, list_prompts

from test_postgres import pg_settings, query  # noqa: F401  (pytest fixtures)


@pytest.fixture(autouse=True)
def _reset_tracer():
    observability.reset()
    yield
    observability.reset()


def write_trace(directory: Path, rows):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"agentops-test-{uuid4().hex}.jsonl"
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                    encoding="utf-8")
    return path


def span(trace_id, span_id, parent, start, duration, user, *, status="ok", stage="interview",
         event="interview.model_round", **extra):
    return {"schema_version": "agentops-v1", "event_name": event, "stage": stage,
            "start_ms": start, "end_ms": start + duration, "duration_ms": duration,
            "status": status, "trace_id": trace_id, "span_id": span_id,
            "parent_span_id": parent, "user_id": user, **extra}


def test_the_prompt_registry_is_stable_and_metadata_only():
    specs = list_prompts()
    assert len(specs) == 5
    from interview_agent.interviews.agent import SYSTEM_PROMPT
    assert describe('interviewer.system').sha256 == fingerprint(SYSTEM_PROMPT)
    assert describe('interviewer.system').sha256 == describe('interviewer.system').sha256
    # No prompt body is stored in the registry entries.
    assert all(SYSTEM_PROMPT[:20] not in (spec.description or '') for spec in specs)


def test_sensitive_keys_never_reach_the_jsonl_file(tmp_path):
    tracer = observability.configure('test', enabled=True, directory=tmp_path)
    assert tracer.enabled
    with tracer.span('provider.complete', stage='provider',
                     prompt_id='interviewer.system', prompt_version=1, prompt_sha256='abcdef123456',
                     tool_name='read_topics', tool_arg_keys=['topic_ids'], model='deepseek-chat',
                     input_tokens=120, output_tokens=30, cost_nano=4000, repair_attempt=1,
                     reason_code='bank_question_text_is_frozen') as span:
        span.set(api_key='SECRET-KEY', authorization='SECRET-AUTH', password='SECRET-PW',
                 secret='SECRET-S', token='SECRET-T', cookie='SECRET-C',
                 resume_text='SECRET-RESUME', answer_text='SECRET-ANSWER',
                 context_bytes=1234)
    tracer.flush()
    text = Path(tracer.path).read_text(encoding='utf-8')
    assert 'SECRET' not in text
    record = json.loads(text.splitlines()[-1])
    for key in ('prompt_id', 'prompt_version', 'prompt_sha256', 'tool_name', 'tool_arg_keys',
                'model', 'input_tokens', 'output_tokens', 'cost_nano', 'repair_attempt',
                'context_bytes', 'reason_code', 'start_ms', 'end_ms', 'duration_ms',
                'trace_id', 'span_id', 'parent_span_id'):
        assert key in record, key
    assert record['tool_arg_keys'] == ['topic_ids']


@pytest.mark.parametrize('url', [
    'https://collector.example.com:4318/v1/traces',
    'http://127.0.0.1:4318', 'http://localhost:4318', 'http://[::1]:4318/v1/traces'])
def test_a_loopback_or_https_otlp_endpoint_is_accepted(url, monkeypatch):
    assert observability.validate_otlp_endpoint(url) == url
    monkeypatch.setenv('INTERVIEW_AGENT_OTLP_ENDPOINT', url)
    assert observability.otlp_endpoint_from_env() == url


@pytest.mark.parametrize('url', [
    'http://203.0.113.10:4318', 'http://10.0.0.5:4318', 'http://169.254.169.254',
    'http://0.0.0.0:4318', 'http://example.com:4318', 'file:///etc/passwd',
    'http://user:pass@127.0.0.1:4318', 'http://127.0.0.1:4318/?q=1', ''])
def test_public_or_malformed_otlp_endpoints_are_refused(url, monkeypatch):
    with pytest.raises(ValueError):
        observability.validate_otlp_endpoint(url)
    monkeypatch.setenv('INTERVIEW_AGENT_OTLP_ENDPOINT', url)
    assert observability.otlp_endpoint_from_env() is None


def test_a_missing_otlp_dependency_degrades_without_breaking_tracing(tmp_path, monkeypatch):
    monkeypatch.setenv('INTERVIEW_AGENT_OTLP_ENDPOINT', 'http://127.0.0.1:4318')
    tracer = observability.configure('test', enabled=True, directory=tmp_path)
    # Whether or not the exporter is installed, the JSONL tracer still works.
    with tracer.span('queue.notification', stage='queue') as span:
        span.ok()
    assert tracer.flush() == 1


@pytest.mark.postgres
def test_trace_listing_detail_waterfall_and_isolation(pg_settings, tmp_path, monkeypatch):
    from test_postgres import client_for, signup

    directory = tmp_path / 'agentops'
    monkeypatch.setenv('INTERVIEW_AGENTOPS_DIR', str(directory))
    with client_for(pg_settings[0]) as anonymous:
        # No session cookie: the trace views are never public.
        assert anonymous.get('/api/observability/traces').status_code == 401
        assert anonymous.get('/api/observability/usage').status_code == 401
    with client_for(pg_settings[0]) as other_client:
        other_client.headers['Origin'] = pg_settings[0].origin
        other = signup(other_client)['user']['id']
    with client_for(pg_settings[0]) as client:
        client.headers['Origin'] = pg_settings[0].origin
        me = signup(client)['user']['id']
        trace_id, foreign = 'a' * 32, 'b' * 32
        write_trace(directory, [
            span(trace_id, 'root0001', None, 1000, 50, me, event='interview.created', stage='api'),
            span(trace_id, 'child001', 'root0001', 1010, 10, me),
            span(trace_id, 'child002', 'root0001', 1035, 15, me, status='error',
                 reason_code='interview_model_limit'),
            span(foreign, 'root0002', None, 2000, 5, other, event='interview.created'),
            span('c' * 32, 'root0003', None, 3000, 5, None, event='interview.created'),
        ])

        listing = client.get('/api/observability/traces').json()
        assert [item['trace_id'] for item in listing['items']] == [trace_id]
        assert listing['items'][0]['spans'] == 3 and listing['items'][0]['status'] == 'error'
        assert listing['items'][0]['error_count'] == 1
        assert listing['trace_enabled'] is False  # tracing itself is not configured

        only_ok = client.get('/api/observability/traces?status=ok').json()['items']
        assert only_ok == []
        only_error = client.get('/api/observability/traces?status=error').json()['items']
        assert [item['trace_id'] for item in only_error] == [trace_id]

        detail = client.get(f'/api/observability/traces/{trace_id}').json()
        assert [item['span_id'] for item in detail['spans']] == ['root0001', 'child001', 'child002']
        assert [item['offset_ms'] for item in detail['spans']] == [0, 10, 35]
        assert [item['duration_ms'] for item in detail['spans']] == [50, 10, 15]
        assert detail['trace']['duration_ms'] == 50

        assert client.get(f'/api/observability/traces/{foreign}').status_code == 404
        assert client.get(f"/api/observability/traces/{'d' * 32}").status_code == 404
        assert client.get(f"/api/observability/traces/{'c' * 32}").status_code == 404


@pytest.mark.postgres
def test_no_trace_file_is_a_safe_empty_list(pg_settings, tmp_path, monkeypatch):
    from test_postgres import client_for, signup

    monkeypatch.setenv('INTERVIEW_AGENTOPS_DIR', str(tmp_path / 'nothing-here'))
    with client_for(pg_settings[0]) as client:
        client.headers['Origin'] = pg_settings[0].origin
        signup(client)
        response = client.get('/api/observability/traces')
        assert response.status_code == 200
        assert response.json() == {'trace_enabled': False, 'items': []}


@pytest.mark.postgres
def test_usage_aggregates_multiple_models_with_p50_and_p95(pg_settings):
    from test_postgres import client_for, create as create_target, signup

    with client_for(pg_settings[0]) as client:
        client.headers['Origin'] = pg_settings[0].origin
        user = signup(client)['user']['id']
        target = create_target(client).json()
        operation = uuid4()
        query(pg_settings[1], '''INSERT INTO app.model_authorizations(id,policy_hash,max_nano)
            VALUES ('obs-auth', %s, 1000000) RETURNING id''', ('a' * 64,))
        query(pg_settings[1], '''INSERT INTO app.operations
            (id,user_id,resource_id,kind,request_id,request_hash,expected_version,input_focus)
            VALUES (%s,%s,%s,'update_target_focus',%s,%s,1,'SQL outbox') RETURNING id''',
            (operation, user, target['id'], 'obs-' + operation.hex, 'a' * 64))

        rows = [('deepseek-chat', 100, 120), ('deepseek-chat', 200, 120),
                ('deepseek-chat', 300, 120), ('deepseek-chat', 400, 120),
                ('llama3.1', 1000, 80)]
        for index, (model, latency, tokens) in enumerate(rows):
            query(pg_settings[1], '''INSERT INTO app.model_http_calls
                (id,authorization_id,operation_id,job_id,attempt,fencing_token,input_hash,
                 payload_hash,payload_bytes,reserved_nano,state,accounted_nano,raw_usage,
                 http_status,response_model,created_at,settled_at)
                VALUES (%s,'obs-auth',%s,%s,1,1,%s,%s,10,1000,'KNOWN',500,%s,200,%s,
                        clock_timestamp() - interval '%s milliseconds', clock_timestamp())
                RETURNING id''',
                (uuid4(), operation, uuid4(), 'b' * 64, 'c' * 64,
                 json.dumps({'prompt_tokens': tokens - 20, 'completion_tokens': 20,
                             'total_tokens': tokens}), model, latency + 50))

        response = client.get('/api/observability/usage')
        assert response.status_code == 200
        body = response.json()
        assert body['summary']['total_calls'] == 5
        assert body['summary']['succeeded'] == 5 and body['summary']['failed'] == 0
        assert body['summary']['unknown_calls'] == 0
        assert body['summary']['total_tokens'] == 560
        assert body['summary']['total_cost_nano'] == 2500
        by_model = {item['model']: item for item in body['by_model']}
        assert set(by_model) == {'deepseek-chat', 'llama3.1'}
        chat = by_model['deepseek-chat']
        assert chat['calls'] == 4
        assert chat['p50_latency_ms'] is not None and chat['p95_latency_ms'] >= chat['p50_latency_ms']
        assert chat['avg_tokens'] == 120 and chat['total_cost_nano'] == 2000
        assert {item['prompt_id'] for item in body['prompts']} >= {'interviewer.system'}

        with client_for(pg_settings[0]) as other:
            other.headers['Origin'] = pg_settings[0].origin
            stranger = signup(other)['user']['id']
            isolated = other.get('/api/observability/usage').json()
            assert isolated['summary']['total_calls'] == 0 and isolated['by_model'] == []
        query(pg_settings[1], 'DELETE FROM app.model_http_calls WHERE operation_id=%s RETURNING id',
              (operation,))
        query(pg_settings[1], 'DELETE FROM app.operations WHERE id=%s RETURNING id', (operation,))
        query(pg_settings[1], "DELETE FROM app.model_authorizations WHERE id='obs-auth' RETURNING id")
    for identity in (user, stranger):
        query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (identity,))
