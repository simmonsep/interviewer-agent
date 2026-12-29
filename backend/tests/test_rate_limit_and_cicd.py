"""v1.0.1: the sliding-window limiter and the deploy/CI contracts, all offline."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from interview_agent.api import rate_limit
from interview_agent.api.rate_limit import RateLimitMiddleware, SlidingWindow, bucket_for

ROOT = Path(__file__).resolve().parents[2]


async def ok(request):
    return JSONResponse({'ok': True})


def make_client(limits, clock, cookie=None):
    app = Starlette(routes=[Route('/health', ok), Route('/api/{rest:path}', ok, methods=['GET', 'POST'])])
    wrapped = RateLimitMiddleware(app, enabled=True, limits=limits, clock=clock)
    client = TestClient(wrapped)
    if cookie:
        client.cookies.set(rate_limit.COOKIE, cookie)
    return client


@pytest.fixture
def clock():
    now = [1000.0]

    def tick(seconds):
        now[0] += seconds
    return now, tick, (lambda: now[0])


LIMITS = {'auth': (1, 60), 'expensive': (2, 60), 'default': (3, 60)}


def test_sliding_window_allows_then_blocks_with_headers(clock):
    now, tick, clock_fn = clock
    client = make_client(LIMITS, clock_fn)
    first = client.get('/api/things')
    assert first.status_code == 200
    assert first.headers['x-ratelimit-limit'] == '3'
    assert first.headers['x-ratelimit-remaining'] == '2'
    assert int(first.headers['x-ratelimit-reset']) >= 0
    client.get('/api/things')
    client.get('/api/things')
    blocked = client.get('/api/things')
    assert blocked.status_code == 429
    assert blocked.json()['error'] == 'rate_limit_exceeded'
    assert blocked.json()['retry_after_seconds'] >= 1
    assert int(blocked.headers['retry-after']) >= 1
    assert blocked.headers['x-ratelimit-remaining'] == '0'


def test_the_window_expires_and_allows_again(clock):
    now, tick, clock_fn = clock
    client = make_client(LIMITS, clock_fn)
    for _ in range(3):
        assert client.get('/api/things').status_code == 200
    assert client.get('/api/things').status_code == 429
    tick(61)
    assert client.get('/api/things').status_code == 200


def test_two_accounts_have_separate_buckets(clock):
    now, tick, clock_fn = clock
    alice = make_client(LIMITS, clock_fn, cookie='alice-session')
    bob = make_client(LIMITS, clock_fn, cookie='bob-session')
    for _ in range(3):
        assert alice.get('/api/things').status_code == 200
    assert alice.get('/api/things').status_code == 429
    assert bob.get('/api/things').status_code == 200


def test_health_is_never_limited(clock):
    now, tick, clock_fn = clock
    client = make_client(LIMITS, clock_fn)
    for _ in range(10):
        response = client.get('/health')
        assert response.status_code == 200
        assert 'x-ratelimit-limit' not in response.headers


def test_auth_is_stricter_than_default_reads(clock):
    now, tick, clock_fn = clock
    client = make_client(LIMITS, clock_fn)
    assert client.post('/api/auth/sign-in/email').status_code == 200
    assert client.post('/api/auth/sign-in/email').status_code == 429
    # reads are a different, looser bucket
    assert client.get('/api/things').status_code == 200


def test_writes_are_expensive_and_disabled_by_default(monkeypatch):
    assert bucket_for('POST', '/api/career-goals/') == 'expensive'
    assert bucket_for('GET', '/api/career-goals/') == 'default'
    assert bucket_for('POST', '/api/auth/sign-up/email') == 'auth'
    monkeypatch.delenv(rate_limit.ENABLED_ENV, raising=False)
    app = Starlette(routes=[Route('/api/x', ok)])
    assert RateLimitMiddleware(app).enabled is False
    monkeypatch.setenv(rate_limit.ENABLED_ENV, '1')
    assert RateLimitMiddleware(app).enabled is True


def test_the_window_keeps_at_most_the_limit():
    window = SlidingWindow({'default': (2, 60)}, clock=lambda: 0.0)
    window.hit('default', 'ip:1')
    window.hit('default', 'ip:1')
    allowed, limit, remaining, retry, reset = window.hit('default', 'ip:1')
    assert not allowed and remaining == 0 and retry == 60


# ---- static contracts ------------------------------------------------------------------
def read(name):
    return (ROOT / name).read_text(encoding='utf-8')


def test_nginx_has_two_limit_zones_and_a_429_status():
    text = read('deploy/nginx.conf.example')
    assert 'limit_req_zone' in text
    for zone in ('auth_zone', 'api_zone'):
        assert f'zone={zone}' in text
        assert f'limit_req zone={zone}' in text
    assert 'limit_req_status 429' in text


def test_the_caddyfile_does_https_sse_and_bounds():
    text = read('deploy/Caddyfile.example')
    assert 'reverse_proxy api:3100' in text
    assert 'flush_interval -1' in text
    assert 'max_size 5MB' in text
    assert 'X-Content-Type-Options nosniff' in text
    # Automatic HTTPS comes from the domain address itself.
    assert re.search(r'^[a-z0-9.-]+\.example\.com \{', text, re.MULTILINE)
    assert not re.search(r'\b\d{1,3}(?:\.\d{1,3}){3}\b', text)


def test_the_publish_workflow_is_least_privilege_and_parametrised():
    text = read('.github/workflows/docker-publish.yml')
    assert "tags: ['v*']" in text and 'workflow_dispatch' in text
    assert 'contents: read' in text and 'packages: write' in text
    for action in ('docker/setup-buildx-action', 'docker/metadata-action',
                   'docker/login-action', 'docker/build-push-action'):
        assert action in text
    assert 'ghcr.io/${{ github.repository }}' in text
    assert '${{ secrets.GITHUB_TOKEN }}' in text
    # No host, user or key is written in the file.
    assert not re.search(r'\b\d{1,3}(?:\.\d{1,3}){3}\b', text)
    assert 'sk-' not in text and 'BEGIN' not in text
