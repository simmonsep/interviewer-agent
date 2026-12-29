"""v1.0-3A: tool-argument normalisation and bounded 429/502/503 retries, all offline.

Every HTTP attempt goes through the transport's ledger hook (a fake with the real
contract): one reserve and one settle per attempt, and only a 200 carries usage.
"""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from interview_agent.billing.config import default_policy
from interview_agent.billing.ledger import BillingUnavailable
from interview_agent.runtime.deepseek import BudgetedTransport
from interview_agent.runtime.response_normalizer import normalize_json_object

RETRYABLE = (429, 502, 503)


# ---- 1. argument normalisation --------------------------------------------------------
def test_legal_json_takes_the_fast_path_without_repairs():
    assert normalize_json_object({'action': 'ask_question'}) == ({'action': 'ask_question'}, [])
    assert normalize_json_object('{"action": "ask_question", "topic_id": "t-1"}') == (
        {'action': 'ask_question', 'topic_id': 't-1'}, [])
    assert normalize_json_object('  {"a": 1}  ') == ({'a': 1}, [])


def test_code_fence_and_trailing_comma_are_repaired():
    value, repairs = normalize_json_object('```json\n{"action": "finish", "summary": "ok",}\n```')
    assert value == {'action': 'finish', 'summary': 'ok'}
    assert repairs == ['code_fence', 'trailing_comma']


def test_a_trailing_comma_inside_a_string_is_not_touched():
    value, repairs = normalize_json_object('{"text": ",}", "list": [1, 2,],}')
    assert value == {'text': ',}', 'list': [1, 2]}
    assert 'trailing_comma' in repairs


def test_an_object_wrapped_in_chinese_text_is_extracted():
    value, repairs = normalize_json_object('好的，参数如下：\n{"action": "ask_question", "topic_id": "sql-isolation"}\n请核对。')
    assert value == {'action': 'ask_question', 'topic_id': 'sql-isolation'}
    assert repairs == ['extracted_object']


@pytest.mark.parametrize('raw', ['{"action": "ask_question"', 'not json at all',
                                '[{"action": "ask_question"}]', '"just a string"', '', None, 42])
def test_truncated_garbage_and_non_objects_are_strictly_rejected(raw):
    with pytest.raises(ValueError, match='invalid_tool_arguments_json'):
        normalize_json_object(raw)


# ---- 2. bounded retry with ledger discipline ----------------------------------------------
class FakeLedger:
    """The real ledger contract for this test: count, cap and settle per attempt."""

    def __init__(self, max_attempts=99):
        self.policy = default_policy()
        self.max_attempts = max_attempts
        self.reserved = []
        self.settled = []

    async def reserve(self, claim, context, payload_hash, payload_bytes):
        if len(self.reserved) >= self.max_attempts:
            raise BillingUnavailable('model_budget_exhausted')
        call_id = f'call-{len(self.reserved) + 1}'
        self.reserved.append({'id': call_id, 'payload_hash': payload_hash,
                              'payload_bytes': payload_bytes})
        return call_id

    async def settle(self, call_id, *, http_status=None, usage=None, response_model=None,
                     error_code=None, response_meta=None, definitive_failure=False):
        self.settled.append({'id': call_id, 'http_status': http_status, 'usage': usage,
                             'error_code': error_code, 'definitive': definitive_failure})
        return http_status == 200 or (definitive_failure and http_status in RETRYABLE)


CLAIM = SimpleNamespace(message=SimpleNamespace(operation_id='op-1', job_id='job-1'),
                        attempt=1, fencing_token=1)


def transport(ledger, handler, sleeps):
    return BudgetedTransport(httpx.MockTransport(handler), ledger, CLAIM, {}, max_retries=2,
                             sleep_fn=sleeps.append)


def request_for(policy):
    body = json.dumps({'model': policy.model, 'thinking': {'type': 'disabled'},
                       'stream': False, 'max_tokens': policy.max_output_tokens,
                       'messages': []}).encode()
    return httpx.Request('POST', policy.endpoint, content=body)


def ok_response():
    return httpx.Response(200, json={'model': 'deepseek-flash',
                                    'usage': {'prompt_tokens': 10, 'completion_tokens': 5,
                                              'total_tokens': 15}})


def test_two_429s_then_200_retries_with_retry_after_and_bills_once():
    ledger = FakeLedger()
    sleeps = []
    statuses = iter([429, 429, 200])

    def handler(request):
        status = next(statuses)
        if status == 429:
            return httpx.Response(429, headers={'retry-after': '0.2'}, json={'error': 'busy'})
        return ok_response()

    async def scenario():
        value = transport(ledger, handler, sleeps)
        async with httpx.AsyncClient(transport=value) as client:
            return await client.post(default_policy().endpoint, content=request_for(default_policy()).content)

    response = asyncio.run(scenario())
    assert response.status_code == 200
    assert len(ledger.reserved) == 3                       # every attempt went through the ledger
    assert [row['http_status'] for row in ledger.settled] == [429, 429, 200]
    # The zero-cost flag is only for the transient failures; the 200 is known by usage.
    assert [row['definitive'] for row in ledger.settled] == [True, True, False]
    assert sum(1 for row in ledger.settled if row['usage'] is not None) == 1  # only the 200
    assert sleeps == [0.2, 0.2]                            # Retry-After, not the exponential
    assert len({row['id'] for row in ledger.reserved}) == 3


def test_exponential_backoff_when_no_retry_after_is_given():
    ledger = FakeLedger()
    sleeps = []
    statuses = iter([502, 502, 200])

    def handler(request):
        status = next(statuses)
        return ok_response() if status == 200 else httpx.Response(status, json={})

    async def scenario():
        value = transport(ledger, handler, sleeps)
        async with httpx.AsyncClient(transport=value) as client:
            return await client.post(default_policy().endpoint, content=request_for(default_policy()).content)

    assert asyncio.run(scenario()).status_code == 200
    assert sleeps == [0.5, 1.0]


def test_persistent_503_exhausts_retries_and_the_budget_fuse_stops_it():
    ledger = FakeLedger(max_attempts=2)
    sleeps = []

    def handler(request):
        return httpx.Response(503, json={})

    async def scenario():
        value = transport(ledger, handler, sleeps)
        async with httpx.AsyncClient(transport=value) as client:
            return await client.post(default_policy().endpoint, content=request_for(default_policy()).content)

    with pytest.raises(BillingUnavailable) as caught:
        asyncio.run(scenario())
    assert caught.value.code == 'model_budget_exhausted'
    assert len(ledger.reserved) == 2                        # the fuse blocked the third attempt
    assert [row['http_status'] for row in ledger.settled] == [503, 503]
    assert all(row['usage'] is None for row in ledger.settled)
    assert sleeps == [0.5, 1.0]


def test_a_persistent_503_with_room_returns_the_last_response():
    ledger = FakeLedger()
    sleeps = []

    def handler(request):
        return httpx.Response(503, json={})

    async def scenario():
        value = transport(ledger, handler, sleeps)
        async with httpx.AsyncClient(transport=value) as client:
            return await client.post(default_policy().endpoint, content=request_for(default_policy()).content)

    assert asyncio.run(scenario()).status_code == 503
    assert len(ledger.reserved) == 3                        # first attempt + two retries


@pytest.mark.parametrize('status', [401, 400, 403, 404, 422])
def test_non_retryable_statuses_are_not_retried(status):
    ledger = FakeLedger()
    sleeps = []
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(status, json={'error': 'no'})

    async def scenario():
        value = transport(ledger, handler, sleeps)
        async with httpx.AsyncClient(transport=value) as client:
            return await client.post(default_policy().endpoint, content=request_for(default_policy()).content)

    with pytest.raises(BillingUnavailable):
        asyncio.run(scenario())
    assert len(calls) == 1 and len(ledger.reserved) == 1 and sleeps == []
    assert ledger.settled[0]['definitive'] is False

