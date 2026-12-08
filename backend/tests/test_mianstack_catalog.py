"""OC-18: anonymous Mianstack catalog and tourist question blocks.

All pages are synthetic. No network, account, key, model or judge is used.
"""
import asyncio
from hashlib import sha256

import httpx
import pytest

from interview_agent.career.content import visible_blocks
from interview_agent.connectors import interview_experiences as experiences_module
from interview_agent.connectors.interview_experiences import (
    MIANSTACK_CATALOG_URL, MIANSTACK_HOST, ExperienceLookup, MianstackCatalog, _original_post_url,
    post_url,
)
from interview_agent.connectors.experience_providers import BRAVE_URL

DETAIL = 'https://mianstack.com/interview/mj-nc-2026-2550'
ORIGINAL = 'https://www.nowcoder.com/discuss/123456789'
ANGLE = '面试官追问：如何从记录中区分评测失败是工具选择错误还是执行错误？'
SEED = '负责评测故障归因'
PII_MARKER = '测试代号西瓜与邮箱 secret-user@example.com'
BODY = f'<html><body><article><p>{ANGLE}</p></article></body></html>'


def scope():
    return {'role': 'ai-application',
            'question_basis': {'text': f'实习岗；{SEED}；{PII_MARKER}'},
            'jd_coverage': [{'id': 'r1', 'quote': SEED, 'candidates': {}}]}


def catalog_payload(question_count=3):
    return {'items': [{
        'id': 'mj-nc-2026-2550', 'url': DETAIL + '/?view=questions',
        'heading': '华为 AI 应用面经', 'organization': '华为',
        'metadata': {'job': 'ai-app'}, 'questionCount': question_count,
        'snippet': 'LangGraph 与评测故障归因',
    }]}


def detail_page(*blocks, original=ORIGINAL):
    quotes = ''.join(f'<blockquote><p>{block}</p></blockquote>' for block in blocks)
    link = f'<a href="{original}">原帖</a>' if original else ''
    return (f'<html><body><div class="timeline-content">{quotes}</div>'
            f'<footer>{link}</footer></body></html>')


def test_catalog_tourist_question_is_read_without_key_and_keeps_provenance():
    calls = []
    admissions = []

    async def admit():
        admissions.append(True)
        return True

    def provider(request):
        calls.append(request)
        path = str(request.url).split('?')[0].rstrip('/')
        if path == MIANSTACK_CATALOG_URL:
            assert request.url.params['q'] == '评测'
            assert request.url.params['job'] == 'ai-app'
            assert request.url.params['page'] == '1'
            assert PII_MARKER not in str(request.url)
            return httpx.Response(200, json=catalog_payload())
        if path == DETAIL:
            assert request.url.params['view'] == 'questions'
            return httpx.Response(200, text=detail_page(
                '简单介绍一下你的项目。', ANGLE),
                headers={'Content-Type': 'text/html; charset=utf-8'})
        raise AssertionError(f'unexpected request {request.url}')

    lookup = ExperienceLookup(lambda: True, '', transport=httpx.MockTransport(provider),
                              catalog=MianstackCatalog(), semantic_passages=True)
    result = asyncio.run(lookup.lookup(scope(), admit))
    assert admissions == []
    assert result['status'] == 'retrieved'
    [source] = result['sources']
    assert source['url'] == ORIGINAL
    assert source['catalog_id'] == 'mj-nc-2026-2550'
    assert source['catalog_url'] == DETAIL
    assert source['read_url'] == DETAIL + '/?view=questions'
    assert source['excerpt'] == ANGLE
    assert lookup.citation(source['id'], ANGLE, SEED)['quote'] == ANGLE
    assert len(calls) == 2


def test_catalog_hit_without_a_topic_question_falls_back_to_the_paid_search():
    calls = []
    admissions = []

    async def admit():
        admissions.append(True)
        return True

    def provider(request):
        calls.append(request)
        path = str(request.url).split('?')[0].rstrip('/')
        if path == MIANSTACK_CATALOG_URL:
            return httpx.Response(200, json=catalog_payload())
        if path == DETAIL:
            return httpx.Response(200, text=detail_page('简单介绍一下你的项目。'),
                                  headers={'Content-Type': 'text/html'})
        if request.url.host == 'api.search.brave.com':
            return httpx.Response(200, json={'web': {'results': [
                {'title': '合成 Agent 面经', 'url': ORIGINAL, 'description': '摘要不是原文。'}]}})
        if str(request.url) == ORIGINAL:
            return httpx.Response(200, text=BODY, headers={'Content-Type': 'text/html'})
        raise AssertionError(f'unexpected request {request.url}')

    lookup = ExperienceLookup(lambda: True, 'mock-key', transport=httpx.MockTransport(provider),
                              catalog=MianstackCatalog(), semantic_passages=True)
    result = asyncio.run(lookup.lookup(scope(), admit))
    assert admissions == [True]
    assert result['status'] == 'retrieved'
    [source] = result['sources']
    assert source['url'] == ORIGINAL
    assert 'catalog_id' not in source and 'catalog_url' not in source
    assert str(calls[2].url).split('?')[0] == BRAVE_URL


def test_catalog_without_a_qualifying_question_and_without_key_stops_before_search():
    calls = []

    async def admit():
        raise AssertionError('free catalog must not consume the paid admission')

    def provider(request):
        calls.append(request)
        path = str(request.url).split('?')[0].rstrip('/')
        if path == MIANSTACK_CATALOG_URL:
            return httpx.Response(200, json=catalog_payload())
        if path == DETAIL:
            return httpx.Response(200, text=detail_page('简单介绍一下你的项目。'),
                                  headers={'Content-Type': 'text/html'})
        raise AssertionError(f'unexpected request {request.url}')

    lookup = ExperienceLookup(lambda: True, '', transport=httpx.MockTransport(provider),
                              catalog=MianstackCatalog(), semantic_passages=True)
    result = asyncio.run(lookup.lookup(scope(), admit))
    assert result == {'status': 'no_passage', 'sources': []}
    assert len(calls) == 2


def test_aggregate_and_direct_pages_deduplicate_on_the_original_post():
    detail = detail_page(ANGLE)
    saved = {'id': 'experience-saved', 'title': '已保存的评测面经', 'url': ORIGINAL,
             'excerpt': ANGLE, 'content_sha256': sha256(detail.encode()).hexdigest(),
             'fetched_at': '', 'target_quote': SEED}

    async def admit():
        return True

    def provider(request):
        path = str(request.url).split('?')[0].rstrip('/')
        if path == MIANSTACK_CATALOG_URL:
            return httpx.Response(200, json=catalog_payload())
        if path == DETAIL:
            return httpx.Response(200, text=detail, headers={'Content-Type': 'text/html'})
        raise AssertionError(f'unexpected request {request.url}')

    lookup = ExperienceLookup(lambda: True, '', transport=httpx.MockTransport(provider),
                              catalog=MianstackCatalog(), semantic_passages=True)
    lookup.seed([saved])
    lookup.status = 'not_requested'
    result = asyncio.run(lookup.lookup(scope(), admit))
    [source] = result['sources']
    assert source['id'] == 'experience-saved'
    assert source['catalog_id'] == 'mj-nc-2026-2550'
    assert source['excerpt'] == ANGLE


def test_post_url_allows_only_the_catalog_interview_path():
    assert post_url(DETAIL + '/?view=questions') == DETAIL
    assert post_url(f'https://{MIANSTACK_HOST}/interview/mj-nc-2026-2550/') == DETAIL
    assert post_url(f'https://{MIANSTACK_HOST}/discuss/1') is None
    assert post_url(f'https://{MIANSTACK_HOST}.evil.example/interview/1') is None
    assert post_url(f'https://{MIANSTACK_HOST}/interview/1/extra') is None
    assert post_url('https://www.nowcoder.com/discuss/123456789') == ORIGINAL


def test_only_a_labelled_original_link_becomes_the_citation():
    related = ('<a href="https://www.nowcoder.com/discuss/999">相关推荐</a>'
               '<a href="https://mianstack.com/interview/mj-nc-2026-2550/">目录</a>')
    assert _original_post_url(related) is None
    assert _original_post_url('<a href="https://www.nowcoder.com/discuss/999#x">原帖</a>') == \
        'https://www.nowcoder.com/discuss/999'


FALLBACK_A = 'https://www.nowcoder.com/discuss/300001'
FALLBACK_B = 'https://www.nowcoder.com/discuss/300002'


def brave_results(*urls):
    return {'web': {'results': [
        {'title': '合成 AI 评测面经', 'url': url, 'description': '索引摘要不是原文。'}
        for url in urls]}}


@pytest.mark.parametrize('hang', ['catalog', 'detail'])
def test_slow_catalog_leaves_time_for_the_configured_fallback(monkeypatch, hang):
    monkeypatch.setattr(experiences_module, 'ROUND_TIMEOUT', 1.0, raising=False)
    monkeypatch.setattr(experiences_module, 'CATALOG_TIMEOUT', 0.05, raising=False)
    calls = []
    admissions = []

    async def admit():
        admissions.append(True)
        return True

    async def provider(request):
        calls.append(str(request.url))
        path = str(request.url).split('?')[0].rstrip('/')
        if path == MIANSTACK_CATALOG_URL:
            if hang == 'catalog':
                await asyncio.sleep(6.5)
            return httpx.Response(200, json=catalog_payload())
        if path == DETAIL:
            await asyncio.sleep(6.5)
            return httpx.Response(200, text=detail_page('简单介绍一下你最近做过的项目？'),
                                  headers={'Content-Type': 'text/html'})
        if request.url.host == 'api.search.brave.com':
            await asyncio.sleep(0.1)
            return httpx.Response(200, json=brave_results(ORIGINAL))
        if str(request.url) == ORIGINAL:
            return httpx.Response(200, text=BODY, headers={'Content-Type': 'text/html'})
        raise AssertionError(f'unexpected request {request.url}')

    lookup = ExperienceLookup(lambda: True, 'mock-key', transport=httpx.MockTransport(provider),
                              catalog=MianstackCatalog(), semantic_passages=True,
                              record_diagnostics=True)
    result = asyncio.run(lookup.lookup(scope(), admit))
    assert result['status'] == 'retrieved'
    assert admissions == [True]
    assert any('api.search.brave.com' in call for call in calls)
    assert any(row.get('result') == 'catalog_deadline' for row in lookup.diagnostics)


@pytest.mark.parametrize('detail_outcome', ['no_target_question', 'http_error'])
def test_catalog_detail_attempt_shares_the_round_page_limit_with_fallback(detail_outcome):
    calls = []
    admissions = []

    async def admit():
        admissions.append(True)
        return True

    def provider(request):
        calls.append(str(request.url))
        path = str(request.url).split('?')[0].rstrip('/')
        if path == MIANSTACK_CATALOG_URL:
            return httpx.Response(200, json=catalog_payload())
        if path == DETAIL:
            if detail_outcome == 'http_error':
                return httpx.Response(500, text='合成错误页')
            return httpx.Response(200, text=detail_page('简单介绍一下你最近做过的项目？'),
                                  headers={'Content-Type': 'text/html'})
        if request.url.host == 'api.search.brave.com':
            return httpx.Response(200, json=brave_results(FALLBACK_A, FALLBACK_B))
        if str(request.url) in (FALLBACK_A, FALLBACK_B):
            return httpx.Response(200, text=BODY, headers={'Content-Type': 'text/html'})
        raise AssertionError(f'unexpected request {request.url}')

    lookup = ExperienceLookup(lambda: True, 'mock-key', transport=httpx.MockTransport(provider),
                              catalog=MianstackCatalog(), semantic_passages=True,
                              record_diagnostics=True)
    result = asyncio.run(lookup.lookup(scope(), admit))
    detail_calls = [call for call in calls if call.split('?')[0].rstrip('/')
                    in (DETAIL, FALLBACK_A, FALLBACK_B)]
    page_calls = [call for call in calls if call in (FALLBACK_A, FALLBACK_B)]
    # A failed or off-topic catalog detail attempt still consumes one page; the paid fallback
    # gets only the one page left in the round.
    assert len(detail_calls) == 2
    assert len(page_calls) == 1
    assert admissions == [True]
    assert result['status'] == 'retrieved'
    assert len(result['sources']) == 1
    assert [row['selection'] for row in lookup.diagnostics[1:]] == ['selected', 'page_limit']


def test_catalog_without_a_candidate_still_allows_two_fallback_detail_pages():
    calls = []
    admissions = []

    async def admit():
        admissions.append(True)
        return True

    def provider(request):
        calls.append(str(request.url))
        path = str(request.url).split('?')[0].rstrip('/')
        if path == MIANSTACK_CATALOG_URL:
            return httpx.Response(200, json={'items': []})
        if path == DETAIL:
            raise AssertionError('no catalog detail should be requested')
        if request.url.host == 'api.search.brave.com':
            return httpx.Response(200, json=brave_results(FALLBACK_A, FALLBACK_B))
        if str(request.url) in (FALLBACK_A, FALLBACK_B):
            return httpx.Response(200, text=BODY, headers={'Content-Type': 'text/html'})
        raise AssertionError(f'unexpected request {request.url}')

    lookup = ExperienceLookup(lambda: True, 'mock-key', transport=httpx.MockTransport(provider),
                              catalog=MianstackCatalog(), semantic_passages=True)
    result = asyncio.run(lookup.lookup(scope(), admit))
    page_calls = [call for call in calls if call in (FALLBACK_A, FALLBACK_B)]
    assert page_calls == [FALLBACK_A, FALLBACK_B]
    assert admissions == [True]
    assert result['status'] == 'retrieved'
    assert {source['url'] for source in result['sources']} == {FALLBACK_A, FALLBACK_B}


def test_expired_round_does_not_consume_the_paid_admission(monkeypatch):
    monkeypatch.setattr(experiences_module, 'ROUND_TIMEOUT', 0.05, raising=False)
    monkeypatch.setattr(experiences_module, 'CATALOG_TIMEOUT', 0.05, raising=False)
    calls = []
    admissions = []

    async def admit():
        admissions.append(True)
        return True

    async def provider(request):
        calls.append(str(request.url))
        await asyncio.sleep(6.5)
        return httpx.Response(200, json=catalog_payload())

    lookup = ExperienceLookup(lambda: True, 'mock-key', transport=httpx.MockTransport(provider),
                              catalog=MianstackCatalog(), semantic_passages=True,
                              record_diagnostics=True)
    result = asyncio.run(lookup.lookup(scope(), admit))
    assert result == {'status': 'unavailable', 'sources': []}
    assert admissions == []
    assert all(MIANSTACK_HOST in call for call in calls)


OUTSIDE_ANGLE = '面试官追问：评测失败时如何从日志区分工具选择错误还是执行错误？'
TIMELINE_ANGLE = '你如何设计一套可重复的评测集来定位失败阶段并核对工具调用？'


def detail_page_with_outside_quote(outside, *blocks, original=ORIGINAL):
    quotes = ''.join(f'<blockquote><p>{block}</p></blockquote>' for block in blocks)
    link = f'<a href="{original}">原帖</a>' if original else ''
    return (f'<html><body><blockquote><p>{outside}</p></blockquote>'
            f'<div class="timeline-content">{quotes}</div>'
            f'<footer>{link}</footer></body></html>')


def test_only_timeline_question_blocks_are_read_as_evidence():
    calls = []

    async def admit():
        raise AssertionError('the free catalog must not consume the paid admission')

    def provider(request):
        calls.append(str(request.url))
        path = str(request.url).split('?')[0].rstrip('/')
        if path == MIANSTACK_CATALOG_URL:
            return httpx.Response(200, json=catalog_payload())
        if path == DETAIL:
            return httpx.Response(200, text=detail_page_with_outside_quote(
                OUTSIDE_ANGLE, '简单介绍一下你的项目。', TIMELINE_ANGLE),
                headers={'Content-Type': 'text/html'})
        raise AssertionError(f'unexpected request {request.url}')

    lookup = ExperienceLookup(lambda: True, '', transport=httpx.MockTransport(provider),
                              catalog=MianstackCatalog(), semantic_passages=True)
    result = asyncio.run(lookup.lookup(scope(), admit))
    assert result['status'] == 'retrieved'
    [source] = result['sources']
    assert source['excerpt'] == TIMELINE_ANGLE
    assert len(calls) == 2


def test_outside_quote_does_not_suppress_fallback_when_the_timeline_has_no_target():
    calls = []
    admissions = []

    async def admit():
        admissions.append(True)
        return True

    def provider(request):
        calls.append(str(request.url))
        path = str(request.url).split('?')[0].rstrip('/')
        if path == MIANSTACK_CATALOG_URL:
            return httpx.Response(200, json=catalog_payload())
        if path == DETAIL:
            return httpx.Response(200, text=detail_page_with_outside_quote(
                OUTSIDE_ANGLE, '简单介绍一下你的项目。'),
                headers={'Content-Type': 'text/html'})
        if request.url.host == 'api.search.brave.com':
            return httpx.Response(200, json=brave_results(ORIGINAL))
        if str(request.url) == ORIGINAL:
            return httpx.Response(200, text=BODY, headers={'Content-Type': 'text/html'})
        raise AssertionError(f'unexpected request {request.url}')

    lookup = ExperienceLookup(lambda: True, 'mock-key', transport=httpx.MockTransport(provider),
                              catalog=MianstackCatalog(), semantic_passages=True)
    result = asyncio.run(lookup.lookup(scope(), admit))
    assert admissions == [True]
    assert result['status'] == 'retrieved'
    [source] = result['sources']
    assert source['url'] == ORIGINAL
    assert 'catalog_id' not in source and 'catalog_url' not in source
    assert any('api.search.brave.com' in call for call in calls)


@pytest.mark.parametrize('preface', [None, 'visible preface'])
def test_hidden_nested_blockquote_does_not_truncate_the_visible_question(preface):
    """A hidden same-tag child must not close the enclosing visible question."""
    intro = f'<p>{preface}</p>' if preface else ''
    html = (f'<div class="timeline-content"><blockquote>{intro}'
            '<div hidden><blockquote>template</blockquote></div>'
            '<p>How do you keep an agent checkpoint durable?</p>'
            '</blockquote></div>')
    expected = 'How do you keep an agent checkpoint durable?'
    if preface:
        expected = f'{preface}\n{expected}'
    assert visible_blocks(html, tag='blockquote', within_classes={'timeline-content'}) == [expected]
