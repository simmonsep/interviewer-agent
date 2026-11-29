import asyncio

import httpx
import pytest

from interview_agent.connectors.public_reference import CATALOG, PreparationReference, explicit_topic

TOPIC = 'langgraph-interrupts'
PASSAGE = 'A node restarts from the beginning when an interrupted execution resumes.'
MARKDOWN = '# Interrupts\n\n' + PASSAGE


def test_an_explicit_langgraph_requirement_routes_to_the_official_topic():
    assert explicit_topic('会话检查点与恢复（LangGraph）') == 'langgraph-checkpoints'
    assert explicit_topic('用 LangGraph 实现人工确认和进程恢复') == TOPIC
    assert explicit_topic('实现写工具幂等和会话恢复') is None
    assert explicit_topic('熟悉 LangGraph 与 Python') is None


@pytest.mark.parametrize('requested,selected', [
    ('LangGraph 的 checkpointer 和 Store 有什么区别', 'langgraph-stores'),
    ('LangGraph的Store与长期记忆', 'langgraph-stores'),
    ('LangGraph 通过 PostgresStore 实现偏好持久化', 'langgraph-stores'),
    ('LangChain 的结构化输出与工具策略', 'langchain-structured-output'),
    ('采用 LangChain ToolStrategy 处理模型输出', 'langchain-structured-output'),
    ('用 LangChain streaming 向网页发送工具进度', 'langchain-streaming'),
    ('LangChain中间件拦截工具调用', 'langchain-middleware'),
    ('处理 Kafka streaming 和连接池生命周期', None),
    ('有项目长期记忆和结构化输出经验', None),
    ('LangGraph 中读取 datastore 里的指标', None),
])
def test_new_official_topics_require_specific_framework_and_concept(requested, selected):
    assert explicit_topic(requested) == selected


def test_official_lookup_favors_uncovered_core_clauses():
    from interview_agent.interviews.jd_coverage import official_reference_targets, requirements

    jd = ('加分项：使用 LangGraph 中断\n'
          '岗位职责：设计 LangChain 中间件做工具权限校验\n'
          '设计 LangChain 流式输出')
    rows = requirements(jd, {})
    assert next(official_reference_targets(rows, jd)).requirement_id == 'r2'
    rows[1]['candidates']['tool-call-middleware'] = 'private_bank'
    selected = next(official_reference_targets(rows, jd))
    assert (selected.topic_id, selected.requirement_id, selected.quote) == ('langchain-streaming', 'r3', '流式输出')


@pytest.mark.parametrize('mentioned_frameworks', ['熟悉 LangChain', '熟悉 LangChain 与 LangGraph'])
def test_streaming_in_another_clause_does_not_choose_langchain(mentioned_frameworks):
    from interview_agent.interviews.jd_coverage import official_reference_targets, requirements

    jd = f'岗位职责：用 Kafka streaming 做数据接入\n{mentioned_frameworks}'
    assert list(official_reference_targets(requirements(jd, {}), jd)) == []


def test_one_jd_clause_can_offer_two_distinct_official_topics():
    from interview_agent.interviews.jd_coverage import official_reference_targets, requirements

    jd = '用 LangChain 流式输出和中间件报告工具执行状态。'
    assert [(target.topic_id, target.requirement_id, target.quote)
            for target in official_reference_targets(requirements(jd, {}), jd)] == [
        ('langchain-streaming', 'r1', '流式输出'),
        ('langchain-middleware', 'r1', '中间件'),
    ]


def test_catalog_lookup_is_one_fixed_get_with_replayable_source():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, text=MARKDOWN)

    async def scenario():
        reader = PreparationReference(lambda: True, transport=httpx.MockTransport(handler))
        assert await reader.lookup('https://unlisted.invalid/?private=1') == {'status': 'unknown_topic'}
        result = await reader.lookup(TOPIC)
        assert result['source']['excerpt'] == PASSAGE
        assert result['source']['url'] == CATALOG[TOPIC].url
        assert reader.citation(TOPIC, PASSAGE)['quote'] == PASSAGE
        assert len(reader.citation(TOPIC, PASSAGE)['content_sha256']) == 64
        assert reader.citation(TOPIC, 'Fabricated text with a fabricated answer') is None
        assert reader.citation('langgraph-checkpoints', PASSAGE) is None
        assert reader.citation('', '') is None
        assert reader.citation_checks == {'accepted': 2, 'quote_rejected': 1, 'source_mismatch': 1, 'not_proposed': 1}
        assert await reader.lookup(TOPIC) == {'status': 'lookup_limit'}

    asyncio.run(scenario())
    assert [(call.method, str(call.url), call.content) for call in calls] == [('GET', CATALOG[TOPIC].url, b'')]
    assert 'authorization' not in calls[0].headers and 'cookie' not in calls[0].headers


def test_revoked_setting_prevents_any_transport_call():
    def unexpected(_):
        pytest.fail('disabled connector reached HTTP')

    reader = PreparationReference(lambda: False, transport=httpx.MockTransport(unexpected))
    assert asyncio.run(reader.lookup(TOPIC)) == {'status': 'disabled'}


@pytest.mark.parametrize('outcome,expected,failure', [
    ('timeout', 'unavailable', 'timeout'),
    ('connection', 'unavailable', 'http_transport'),
    ('redirect', 'unavailable', 'http_status'),
    ('not_found', 'unavailable', 'http_status'),
    ('html', 'unavailable', 'unexpected_content_type'),
    ('large', 'unavailable', 'body_over_limit'),
    ('encoding', 'unavailable', 'invalid_encoding'),
    ('empty', 'no_passage', 'no_unique_locator'),
    ('code', 'no_passage', 'no_unique_locator'),
    ('ambiguous', 'no_passage', 'no_unique_locator'),
])
def test_lookup_failures_do_not_create_evidence(outcome, expected, failure):
    def handler(request):
        if outcome == 'timeout':
            raise httpx.ReadTimeout('synthetic timeout', request=request)
        if outcome == 'connection':
            raise httpx.ConnectError('synthetic transport failure', request=request)
        if outcome == 'redirect':
            return httpx.Response(302, headers={'Location': 'https://unlisted.invalid/'})
        if outcome == 'not_found':
            return httpx.Response(404)
        if outcome == 'html':
            return httpx.Response(200, text='<title>Interrupts</title>',
                                  headers={'Content-Type': 'text/html'})
        if outcome == 'encoding':
            return httpx.Response(200, content=bytes([255]), headers={'Content-Type': 'text/markdown'})
        body = {
            'large': MARKDOWN + '\n' + 'x' * (128 * 1024),
            'empty': '# Interrupts\n\nSome other content',
            'code': '# Interrupts\n\n```python\n' + PASSAGE + '\n```',
            'ambiguous': MARKDOWN + '\n' + 'Documentation that says a ' + PASSAGE[2:],
        }[outcome]
        return httpx.Response(200, text=body)

    reader = PreparationReference(lambda: True, transport=httpx.MockTransport(handler))
    assert asyncio.run(reader.lookup(TOPIC)) == {'status': expected}
    assert reader.diagnostic['failure'] == failure
    assert reader.citation(TOPIC, PASSAGE) is None
