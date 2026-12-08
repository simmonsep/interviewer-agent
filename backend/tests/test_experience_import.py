from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from interview_agent.question_banks.repository import BankRepository
from test_postgres import client, client_for, pg_settings, signup  # noqa: F401


pytestmark = pytest.mark.postgres
PREVIEWS = '/api/question-banks/experience-previews'
IMPORTS = '/api/question-banks/experience-imports'


def post(client, path, payload, key=None):
    return client.post(path, json=payload, headers={'Idempotency-Key': key or uuid4().hex})


def preview(client, count, marker='工具'):
    source = '\n'.join(f'如何验证{marker}场景 {index} 的失败处理？' for index in range(count))
    response = post(client, PREVIEWS, {'source_text': source})
    assert response.status_code == 201, response.text
    return response.json()


def request_for(saved):
    return {'source_sha256': saved['source_sha256'], 'role': 'ai-application',
            'questions': [{'start': item['start']} for item in saved['questions']]}


def confirm(client, saved, request=None, key=None):
    return post(client, f"{PREVIEWS}/{saved['preview_id']}/commit", request or request_for(saved), key)


@pytest.mark.parametrize('size,groups', [(1, [1]), (20, [20]), (31, [20, 11]), (41, [20, 20, 1])])
def test_import_groups_keep_source_order_and_frozen_bank_refs(client, size, groups):
    signup(client)
    saved = preview(client, size)
    request = request_for(saved)
    request['questions'].reverse()
    request['questions'][-1]['question'] = '重试之前怎样确认工具是否已执行？'
    response = confirm(client, saved, request)
    assert response.status_code == 201, response.text
    receipt = response.json()
    assert [bank['item_count'] for bank in receipt['banks']] == groups
    assert [item['start'] for item in receipt['questions']] == [item['start'] for item in saved['questions']]
    assert receipt['questions'][0]['question'] == request['questions'][-1]['question']
    assert receipt['questions'][0]['original_question'] == saved['questions'][0]['question']
    assert receipt['source_text'] == saved['source_text']
    for bank in receipt['banks']:
        ref = {key: bank[key] for key in ('bank_id', 'version')}
        version = client.get(f"/api/question-banks/{bank['bank_id']}/versions/{bank['version']}").json()
        mapped = [item for item in receipt['questions'] if item['bank'] == ref]
        assert len(mapped) == bank['item_count']
        for source, item in zip(mapped, version['document']['items'], strict=True):
            assert source['quote'] == saved['source_text'][source['start']:source['end']]
            assert item['item_id'] == source['item_id'] and item['question'] == source['question']
            assert item['reference'] == '' and item['roles'] == ['ai-application']
    assert client.get(PREVIEWS + '/latest').json()['import_id'] == receipt['import_id']
    assert client.get(f"{IMPORTS}/{receipt['import_id']}").json() == receipt


def test_import_is_idempotent_across_tabs_and_owner_scoped(client, pg_settings):
    signup(client)
    first = preview(client, 3)
    second = preview(client, 3)
    selected = request_for(first)
    selected['questions'].pop(1)
    keys = [uuid4().hex, uuid4().hex]
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda pair: confirm(client, pair[0], selected, pair[1]),
                                   zip((first, second), keys, strict=True)))
    assert sorted(result.status_code for result in results) == [200, 201]
    receipt = results[0].json()
    assert receipt == results[1].json() and len(receipt['questions']) == 2
    assert [item['start'] for item in receipt['questions']] == [entry['start'] for entry in selected['questions']]
    assert confirm(client, first, selected, keys[0]).json() == receipt
    assert confirm(client, second, selected, keys[1]).json() == receipt
    assert client.get(PREVIEWS + '/latest').json()['import_id'] == receipt['import_id']
    changed = {**selected, 'role': 'java-backend'}
    assert confirm(client, second, changed, keys[1]).json() == {'code': 'idempotency_conflict'}
    assert confirm(client, second, changed).json() == {'code': 'experience_preview_already_confirmed'}
    with client_for(pg_settings[0]) as other:
        other.headers['Origin'] = pg_settings[0].origin
        signup(other)
        assert confirm(other, first, selected).status_code == 404
        assert other.get(f"{IMPORTS}/{receipt['import_id']}").status_code == 404


def test_import_rejects_bad_selection_and_capacity_without_creating_banks(client):
    signup(client)
    seed = preview(client, 361, '已有')
    assert confirm(client, seed).status_code == 201
    saved = preview(client, 21)
    plan = request_for(saved)
    assert confirm(client, saved, {**plan, 'source_sha256': '0' * 64}).json() == {
        'code': 'experience_preview_changed',
    }
    assert confirm(client, saved, {**plan, 'questions': [{'start': 50_000}]}).json() == {
        'code': 'experience_question_unavailable',
    }
    response = confirm(client, saved, plan)
    assert response.status_code == 409 and response.json() == {'code': 'question_bank_limit'}
    assert client.get(PREVIEWS + '/latest').json()['import_id'] is None
    assert len([bank for bank in client.get('/api/question-banks').json()['banks'] if bank['origin'] == 'private']) == 19
    assert confirm(client, saved, {**plan, 'questions': plan['questions'][:20]}).status_code == 201


def test_import_rolls_back_if_a_later_bank_version_fails(client, monkeypatch):
    signup(client)
    saved = preview(client, 31)
    key = uuid4().hex
    before = client.get('/api/question-banks').json()
    insert = BankRepository._insert_bank_version
    calls = 0

    async def failing_insert(self, *args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError('test-only second bank failure')
        return await insert(self, *args)

    with monkeypatch.context() as patch:
        patch.setattr(BankRepository, '_insert_bank_version', failing_insert)
        assert confirm(client, saved, key=key).status_code == 500
    assert calls == 2
    assert client.get('/api/question-banks').json() == before
    assert client.get(PREVIEWS + '/latest').json()['import_id'] is None
    assert confirm(client, saved, key=key).status_code == 201
