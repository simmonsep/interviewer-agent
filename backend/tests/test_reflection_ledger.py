"""GEPA reflection spends through the ledger: rows, accumulation, caps and UNKNOWN."""
from uuid import uuid4

import httpx
import pytest

from interview_agent.billing.ledger import BillingUnavailable, authorize
from interview_agent.evaluation.reflection_ledger import LedgeredReflection
from interview_agent.interviews.billing import InterviewPolicy
from test_postgres import arun, pg_settings, query  # noqa: F401  (fixtures)

pytestmark = [pytest.mark.postgres]
USAGE = {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120}


def policy():
    return InterviewPolicy.load('configs/ja05-deepseek-flash.json')


def completion(usage=USAGE):
    return {'id': 'offline', 'object': 'chat.completion', 'model': 'DeepSeek-V4.1-Flash-1017',
            'choices': [{'index': 0, 'finish_reason': 'stop',
                         'message': {'role': 'assistant', 'content': '改进后的指令'}}],
            'usage': usage}


@pytest.fixture
def authorized(pg_settings):  # noqa: F811
    identities = []

    def create(limit=200_000_000):
        identity = f'test-{uuid4().hex}'
        arun(authorize(pg_settings[1], policy(), identity, limit))
        identities.append(identity)
        return identity
    yield create
    for identity in identities:
        query(pg_settings[1], 'DELETE FROM app.model_http_calls WHERE authorization_id=%s '
                              'RETURNING id', (identity,))
        query(pg_settings[1], 'DELETE FROM app.model_authorizations WHERE id=%s RETURNING id',
              (identity,))


def calls(pg_settings, identity):  # noqa: F811
    return query(pg_settings[1], 'SELECT state, accounted_nano, reserved_nano '
                                 'FROM app.model_http_calls WHERE authorization_id=%s '
                                 'ORDER BY created_at', (identity,))


def test_a_reflection_call_is_reserved_settled_and_counted(authorized, pg_settings):  # noqa: F811
    identity = authorized()
    reflection = LedgeredReflection(pg_settings[1].conninfo(), policy(), identity, 'offline-key',
                                   operation_id=str(uuid4()),
                                   inner=httpx.MockTransport(lambda request: httpx.Response(
                                       200, json=completion())))
    assert reflection('请改进追问指令') == '改进后的指令'
    assert reflection('再改一次') == '改进后的指令'
    rows = calls(pg_settings, identity)
    assert len(rows) == 2
    assert {row['state'] for row in rows} == {'KNOWN'}
    assert all(row['accounted_nano'] and row['accounted_nano'] <= row['reserved_nano']
               for row in rows)


def test_the_money_cap_refuses_the_next_call_without_a_row(authorized, pg_settings):  # noqa: F811
    identity = authorized(limit=policy().reservation_nano)   # room for exactly one reserve
    reflection = LedgeredReflection(pg_settings[1].conninfo(), policy(), identity, 'offline-key',
                                   operation_id=str(uuid4()),
                                   inner=httpx.MockTransport(lambda request: httpx.Response(
                                       200, json=completion())))
    reflection('第一次')
    before = len(calls(pg_settings, identity))
    with pytest.raises(BillingUnavailable) as refused:
        reflection('第二次')
    assert refused.value.code == 'model_budget_exhausted'
    assert len(calls(pg_settings, identity)) == before


def test_an_unknown_usage_pauses_the_authorization(authorized, pg_settings):  # noqa: F811
    identity = authorized()
    reflection = LedgeredReflection(pg_settings[1].conninfo(), policy(), identity, 'offline-key',
                                   operation_id=str(uuid4()),
                                   inner=httpx.MockTransport(lambda request: httpx.Response(
                                       200, json=completion(usage=None))))
    with pytest.raises(BillingUnavailable) as first:
        reflection('没有 usage 的响应')
    assert first.value.code == 'model_usage_unknown'
    rows = calls(pg_settings, identity)
    assert rows[-1]['state'] == 'UNKNOWN'
    state = query(pg_settings[1], 'SELECT state FROM app.model_authorizations WHERE id=%s',
                  (identity,))[0]['state']
    assert state == 'PAUSED'
    with pytest.raises(BillingUnavailable) as refused:
        reflection('之后')
    assert refused.value.code == 'model_usage_unknown'

def test_the_transport_and_the_ledger_reconcile(authorized, pg_settings):  # noqa: F811
    """S12: every HTTP request the transport made has exactly one ledger row."""
    identity = authorized()
    sent = []

    def handler(request):
        sent.append(str(request.url))
        return httpx.Response(200, json=completion())

    reflection = LedgeredReflection(pg_settings[1].conninfo(), policy(), identity, 'offline-key',
                                    operation_id=str(uuid4()),
                                    inner=httpx.MockTransport(handler))
    reflection('一')
    reflection('二')
    rows = calls(pg_settings, identity)
    assert len(sent) == len(rows) == 2, (len(sent), len(rows))
    assert all(row['state'] == 'KNOWN' for row in rows)