"""Sliding-window request limiter (standard library only, no new dependency).

Off unless INTERVIEW_AGENT_RATE_LIMIT_ENABLED is truthy, so the offline suites and the
Playwright regressions never see it unless a test injects its own limits. Three tiers:

- ``auth``      sign-in / sign-up (the cheapest way to guess a password);
- ``expensive`` every non-GET API write (interviews, preparations, rewrites, backup import);
- ``default``   ordinary reads.

``/health`` is never limited. The identity is the account when one is known: the opaque
session cookie is hashed (never stored) so one account's requests share a bucket without
a database read in the middleware; otherwise the client IP is used.
"""
from __future__ import annotations

import hashlib
import os
import time
from collections import deque

from starlette.responses import JSONResponse

ENABLED_ENV = 'INTERVIEW_AGENT_RATE_LIMIT_ENABLED'
COOKIE = 'py_interview_session'
EXEMPT_PATHS = ('/health',)
DEFAULT_LIMITS = {'auth': (20, 60), 'expensive': (30, 60), 'default': (120, 60)}
READ_METHODS = ('GET', 'HEAD', 'OPTIONS')


def enabled_from_env():
    return os.environ.get(ENABLED_ENV, '').strip().lower() in {'1', 'on', 'true', 'yes'}


def bucket_for(method, path):
    """auth wins over expensive; reads are the default tier."""
    if path.startswith('/api/auth/'):
        return 'auth'
    if method not in READ_METHODS:
        return 'expensive'
    return 'default'


def identity_for(scope):
    """`user:<hash>` from the session cookie, else `ip:<client>`.

    The cookie hash is a stable per-account identity that keeps the token itself out
    of memory and logs; it is not a claim about who the user is (the API still
    authenticates every request).
    """
    state = (scope.get('state') or {}).get('user_id')
    if state:
        return f'user:{state}'
    headers = dict(scope.get('headers') or [])
    raw = headers.get(b'cookie') or b''
    for part in raw.decode('latin-1').split(';'):
        name, _, value = part.strip().partition('=')
        if name == COOKIE and value:
            return 'user:' + hashlib.sha256(value.encode()).hexdigest()[:16]
    client = scope.get('client') or ('unknown', 0)
    return f'ip:{client[0]}'


class SlidingWindow:
    """Per-key timestamps in one process; an event loop is single-threaded by design."""

    def __init__(self, limits=None, clock=time.monotonic):
        self.limits = dict(limits or DEFAULT_LIMITS)
        self.clock = clock
        self._events = {}

    def hit(self, bucket, identity):
        """Record one request; return (allowed, limit, remaining, retry_after, reset)."""
        limit, window = self.limits[bucket]
        now = self.clock()
        key = (bucket, identity)
        events = self._events.setdefault(key, deque())
        while events and events[0] <= now - window:
            events.popleft()
        allowed = len(events) < limit
        if allowed:
            events.append(now)
        remaining = max(0, limit - len(events))
        reset = int(window - (now - events[0])) if events else window
        retry_after = max(1, int(window - (now - events[0]))) if not allowed else 0
        if not events:
            self._events.pop(key, None)
        return allowed, limit, remaining, retry_after, max(0, reset)


class RateLimitMiddleware:
    """ASGI middleware: 429 with Retry-After, and X-RateLimit headers on every response."""

    def __init__(self, app, *, enabled=None, limits=None, clock=time.monotonic):
        self.app = app
        self.enabled = enabled_from_env() if enabled is None else bool(enabled)
        self.window = SlidingWindow(limits, clock=clock)

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or not self.enabled or scope['path'] in EXEMPT_PATHS:
            return await self.app(scope, receive, send)
        bucket = bucket_for(scope['method'], scope['path'])
        allowed, limit, remaining, retry_after, reset = self.window.hit(
            bucket, identity_for(scope))
        headers = [(b'x-ratelimit-limit', str(limit).encode()),
                   (b'x-ratelimit-remaining', str(remaining).encode()),
                   (b'x-ratelimit-reset', str(reset).encode())]
        if not allowed:
            response = JSONResponse(
                {'error': 'rate_limit_exceeded', 'retry_after_seconds': retry_after}, 429,
                headers={'Retry-After': str(retry_after)})
            await response(scope, receive, self._with_headers(send, headers))
            return

        async def send_with_headers(message):
            if message['type'] == 'http.response.start':
                message = {**message, 'headers': [*message['headers'], *headers]}
            await send(message)

        await self.app(scope, receive, send_with_headers)

    @staticmethod
    def _with_headers(send, headers):
        async def wrapped(message):
            if message['type'] == 'http.response.start':
                message = {**message, 'headers': [*message['headers'], *headers]}
            await send(message)
        return wrapped
