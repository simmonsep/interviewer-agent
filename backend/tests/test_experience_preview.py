from uuid import uuid4

import pytest

from interview_agent.question_banks.experience_preview import extract_questions
from test_postgres import client, client_for, pg_settings, signup  # noqa: F401


def test_extracts_mixed_notes_in_order_with_verbatim_quotes():
    source = ('周五做了 Agent 开发一面。当天线上网络不太稳定。\r\n'
              '第一轮：\r\n'
              '工具超时怎么办？一次调用里有哪些信息要留到追踪日志？\r\n'
              '答：我先设超时。会不会重复触发写入？这里我没回答好。\r\n'
              ' - 面试官追问了如何避免重复写入\r\n'
              '如何处理人工确认后的恢复\r\n'
              '1、工具超时怎么办？\r\n'
              'https://example.test/post?id=1')
    result = extract_questions(source)
    questions = result['questions']
    assert [(item['question'], item['kind']) for item in questions] == [
        ('工具超时怎么办？', 'explicit'),
        ('一次调用里有哪些信息要留到追踪日志？', 'explicit'),
        ('如何避免重复写入', 'reported'),
        ('如何处理人工确认后的恢复', 'explicit'),
    ]
    for item in questions:
        assert source[item['start']:item['end']] == item['quote']


def test_preview_has_no_bank_capacity_truncation_and_marks_long_questions():
    source = '\n'.join([*(f'如何验证第 {i} 种故障？' for i in range(31)), '如何处理' + '长' * 1000])
    result = extract_questions(source)
    assert len(result['questions']) == 31
    assert result['questions'][-1]['question'] == '如何验证第 30 种故障？'
    assert result['overlong_questions'] == 1
    assert extract_questions('电话面试约了半个小时。面试结束。')['questions'] == []


@pytest.mark.postgres
def test_experience_preview_survives_reopen_but_is_private_and_separate_from_banks(client, pg_settings):
    path = '/api/question-banks/experience-previews'
    source = '面试了一轮。怎么从 trace 定位坏步骤？\r\n面试官问了如何让写操作幂等'
    signup(client)
    initial_banks = client.get('/api/question-banks').json()
    assert client.get(path + '/latest').json() is None
    headers = {'Idempotency-Key': uuid4().hex}
    response = client.post(path, json={'source_text': source}, headers=headers)
    assert response.status_code == 201, response.text
    saved = response.json()
    assert saved['source_text'] == source
    assert len(saved['questions']) == 2
    replay = client.post(path, json={'source_text': source}, headers=headers)
    assert replay.status_code == 200 and replay.json() == saved
    conflict = client.post(path, json={'source_text': '变更了原文'}, headers=headers)
    assert conflict.status_code == 409 and conflict.json()['code'] == 'idempotency_conflict'
    explicit = path + '/' + saved['preview_id']
    assert client.get(path + '/latest').json() == saved
    assert client.get(explicit).json() == saved
    assert client.get('/api/question-banks').json() == initial_banks
    for invalid in ('  ', '你' * 20_001, '内容\x00'):
        result = client.post(path, json={'source_text': invalid}, headers={'Idempotency-Key': uuid4().hex})
        assert result.status_code == 400
    with client_for(pg_settings[0]) as other:
        other.headers['Origin'] = pg_settings[0].origin
        assert other.get(path + '/latest').status_code == 401
        signup(other)
        assert other.get(explicit).status_code == 404
        assert other.get(path + '/latest').json() is None
    long_source = '原' * 19_998 + '\n？'
    long_result = client.post(path, json={'source_text': long_source}, headers={'Idempotency-Key': uuid4().hex})
    assert long_result.status_code == 201, long_result.text
    assert client.get(path + '/latest').json()['source_text'] == long_source
    oversized_wire = client.post(path, json={'source_text': '原' * 50_000}, headers={'Idempotency-Key': uuid4().hex})
    assert oversized_wire.status_code == 413
