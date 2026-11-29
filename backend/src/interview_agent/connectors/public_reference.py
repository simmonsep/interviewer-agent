"""Bounded preparation lookup over an explicit catalog of official documentation."""
import asyncio
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import re

import httpx

CONNECTOR_ID = 'preparation-reference'
MAX_BYTES = 128 * 1024


@dataclass(frozen=True)
class Source:
    title: str
    url: str
    locator: str


@dataclass(frozen=True)
class ReferenceTarget:
    topic_id: str
    quote: str
    requirement_id: str = ''


CATALOG = {
    'langgraph-checkpoints': Source(
        'LangGraph · Persistence',
        'https://docs.langchain.com/oss/python/langgraph/persistence.md',
        "graph state as checkpoints",
    ),
    'langgraph-interrupts': Source(
        'LangGraph · Interrupts',
        'https://docs.langchain.com/oss/python/langgraph/interrupts.md',
        'node restarts from the beginning',
    ),
    'langgraph-stores': Source(
        'LangGraph · Stores',
        'https://docs.langchain.com/oss/python/langgraph/stores.md',
        'Compile the graph with both the checkpointer and the store',
    ),
    'langchain-structured-output': Source(
        'LangChain · Structured output',
        'https://docs.langchain.com/oss/python/langchain/structured-output.md',
        "For models that don't support native structured output",
    ),
    'langchain-streaming': Source(
        'LangChain · Streaming',
        'https://docs.langchain.com/oss/python/langchain/streaming.md',
        'choose from `updates` (agent progress)',
    ),
    'langchain-middleware': Source(
        'LangChain · Custom middleware',
        'https://docs.langchain.com/oss/python/langchain/middleware/custom.md',
        'once (normal flow), or multiple times (retry logic)',
    ),
}

# Order resolves multiple concepts in a single clause. JD section priority is decided separately.
TOPIC_MATCHERS = {
    'langgraph-interrupts': ('langgraph', r'\binterrupt(?:s|ion)?\b|中断|人工确认'),
    'langgraph-stores': ('langgraph', r'\b(?:stores?|postgresstore|inmemorystore)\b|跨线程记忆|长期记忆|long-term memory'),
    'langgraph-checkpoints': ('langgraph', r'\bcheckpoint(?:s|ers?|ing)?\b|检查点|会话恢复|持久化'),
    'langchain-structured-output': ('langchain', r'\b(?:structured output|toolstrategy|providerstrategy)\b|结构化输出'),
    'langchain-streaming': ('langchain', r'\b(?:streaming|stream_mode|stream_events)\b|流式输出|流式响应|流式事件'),
    'langchain-middleware': ('langchain', r'\b(?:middleware|a?wrap_tool_call|a?wrap_model_call)\b|中间件'),
}
FRAMEWORKS = frozenset(framework for framework, _ in TOPIC_MATCHERS.values())
TOPICS_REQUIRING_LOCAL_FRAMEWORK = frozenset({'langchain-streaming', 'langchain-middleware'})


def reference_anchor(topic_id, target):
    """Suggest the exact source-relevant portion of the frozen requirement."""
    matcher = TOPIC_MATCHERS.get(topic_id)
    match = re.search(matcher[1], target, re.IGNORECASE | re.ASCII) if matcher else None
    return match.group() if match else ''


def matching_topics(target, *, framework_context=''):
    """Match the clause's concept, preserving clear cross-clause matches for established topics."""
    text = target.casefold()
    context = framework_context.casefold()
    frameworks = {framework for framework in FRAMEWORKS if framework in text}
    context_frameworks = {framework for framework in FRAMEWORKS if framework in context}
    return [topic for topic, (framework, _) in TOPIC_MATCHERS.items()
            if (framework in frameworks or (not frameworks and context_frameworks == {framework}
                and topic not in TOPICS_REQUIRING_LOCAL_FRAMEWORK))
            and reference_anchor(topic, target)]


def explicit_topic(target):
    return next(iter(matching_topics(target)), None)


def wiki_reference_topic(question):
    """The frozen, published question can stand in for this official lookup."""
    topic_id = (question.get('wiki') or {}).get('topic_key')
    official = question.get('public_reference') or {}
    source = CATALOG.get(topic_id)
    return topic_id if source and official.get('id') == topic_id and official.get('url') == source.url else None


def passage(text, locator):
    if not text.lstrip().startswith(('#', '>')):
        return ''
    fence = None
    matches = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(('~~~', '```')):
            marker = line[:3]
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
        elif not fence and not line.startswith(('#', '>', '<', '|')):
            if locator in line and 20 <= len(line) <= 420:
                matches.append(line)
    return matches[0] if len(matches) == 1 else ''


class PreparationReference:
    """One attempt per planning run. URLs come from the host, never from tool arguments."""

    def __init__(self, enabled, *, transport=None):
        self.enabled = enabled
        self.transport = transport
        self.status = 'not_requested'
        self.source = None
        self.target: ReferenceTarget | None = None
        self.diagnostic = {}
        self.scope_deliveries = 0
        self.citation_checks = Counter()

    async def lookup(self, topic_id):
        source = CATALOG.get(topic_id)
        if source is None:
            return {'status': 'unknown_topic'}
        if self.status != 'not_requested':
            return {'status': 'lookup_limit'}
        if not self.enabled():
            self.status = 'disabled'
            return {'status': self.status}
        self.status = 'unavailable'
        try:
            async with asyncio.timeout(5), httpx.AsyncClient(
                    transport=self.transport, follow_redirects=False, trust_env=False,
                    headers={'Accept': 'text/markdown, text/plain',
                             'User-Agent': 'interview-agent-preparation-reference/1'}) as client:
                async with client.stream('GET', source.url) as response:
                    content_type = response.headers.get('content-type', '').split(';')[0].strip().lower()
                    self.diagnostic['http_status'] = response.status_code
                    if response.status_code != 200:
                        self.diagnostic['failure'] = 'http_status'
                        return {'status': self.status}
                    if content_type not in ('text/markdown', 'text/plain'):
                        self.diagnostic['failure'] = 'unexpected_content_type'
                        return {'status': self.status}
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > MAX_BYTES:
                            self.diagnostic['failure'] = 'body_over_limit'
                            return {'status': self.status}
                        body.extend(chunk)
            text = body.decode('utf-8')
        except (TimeoutError, httpx.TimeoutException):
            self.diagnostic['failure'] = 'timeout'
            return {'status': self.status}
        except httpx.HTTPError:
            self.diagnostic['failure'] = 'http_transport'
            return {'status': self.status}
        except UnicodeError:
            self.diagnostic['failure'] = 'invalid_encoding'
            return {'status': self.status}

        # Extract a narrow passage from Markdown prose, never an HTML, code or title-only result.
        excerpt = passage(text, source.locator)
        if not excerpt:
            self.status = 'no_passage'
            self.diagnostic['failure'] = 'no_unique_locator'
            return {'status': self.status}
        self.source = {
            'id': topic_id, 'title': source.title, 'url': source.url, 'excerpt': excerpt,
            'content_sha256': sha256(body).hexdigest(),
            'fetched_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        }
        self.status = 'retrieved'
        return {'status': self.status, 'source': self.source}

    def citation(self, source_id, quote):
        if not self.source:
            return None
        if not source_id and not quote:
            self.citation_checks['not_proposed'] += 1
            return None
        if source_id != self.source['id']:
            self.citation_checks['source_mismatch'] += 1
            return None
        if not isinstance(quote, str) or not (20 <= len(quote) <= 300 and quote in self.source['excerpt']):
            self.citation_checks['quote_rejected'] += 1
            return None
        self.citation_checks['accepted'] += 1
        return {key: value for key, value in self.source.items() if key != 'excerpt'} | {'quote': quote}
