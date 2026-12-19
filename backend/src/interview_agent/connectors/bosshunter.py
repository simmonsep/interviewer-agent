"""Independent loopback HTTP adapter for a user-run BossHunter (read-only).

No BossHunter source is copied or bundled here: this is our own client for the
local web API the user starts on their own machine. Only GET is implemented,
only loopback origins are accepted, redirects are never followed and every
response is bounded before it is parsed.
"""
import asyncio
import json
from datetime import datetime, timezone
from typing import Annotated, Literal

import httpx
from pydantic import Field, field_validator

from interview_agent.contracts.common import Contract
from interview_agent.storage.errors import ApiError

from .bosshunter_settings import validate_base_url

CONNECTOR_ID = 'bosshunter-local'
MAX_BYTES = 512 * 1024
HEALTH_TIMEOUT = 3.0
JOBS_TIMEOUT = 10.0
DEFAULT_LIMIT = 5
MAX_LIMIT = 10
USER_AGENT = 'interview-agent-bosshunter-loopback/1 (read-only)'
HEALTH_PATHS = ('/health', '/api/health')
JOBS_PATH = '/api/jobs'
MAX_ROWS = 50


class BossHunterJob(Contract):
    source_job_id: str
    title: str
    company: str | None = None
    cities: list[str] = []
    recruitment_label: str | None = None
    responsibilities: str = ''
    requirements: str = ''
    raw_text: str = ''
    source_url: str | None = None


class BossHunterHealth(Contract):
    connector_id: Literal['bosshunter-local'] = CONNECTOR_ID
    base_url: str
    status: Literal['ok'] = 'ok'
    version: str | None = None
    observed_at: datetime

    @field_validator('observed_at')
    @classmethod
    def aware_time(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError('timezone_required')
        return value


class BossHunterJobs(Contract):
    connector_id: Literal['bosshunter-local'] = CONNECTOR_ID
    base_url: str
    keyword: str
    limit: int
    total: int | None = None
    jobs: Annotated[list[BossHunterJob], Field(max_length=MAX_LIMIT)] = []
    observed_at: datetime

    @field_validator('observed_at')
    @classmethod
    def aware_time(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError('timezone_required')
        return value


async def _get(base_url, path, *, timeout, client=None, params=None):
    base = validate_base_url(base_url)
    owned = client is None
    if owned:
        client = httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False)
    try:
        async with asyncio.timeout(timeout):
            async with client.stream('GET', base + path, params=params,
                                     headers={'User-Agent': USER_AGENT},
                                     follow_redirects=False) as response:
                status = response.status_code
                if 300 <= status < 400:
                    raise ApiError('bosshunter_redirect_refused', 400)
                if status != 200:
                    raise ApiError('bosshunter_invalid_payload', 400)
                if 'json' not in (response.headers.get('content-type') or '').lower():
                    raise ApiError('bosshunter_invalid_payload', 400)
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    if len(body) + len(chunk) > MAX_BYTES:
                        raise ApiError('bosshunter_response_too_large', 400)
                    body.extend(chunk)
    except (TimeoutError, httpx.TimeoutException):
        raise ApiError('bosshunter_timeout', 504) from None
    except httpx.HTTPError:
        raise ApiError('bosshunter_unreachable', 502) from None
    finally:
        if owned:
            await client.aclose()
    try:
        return json.loads(bytes(body))
    except (ValueError, UnicodeDecodeError):
        raise ApiError('bosshunter_invalid_payload', 400) from None


def _health_ok(payload) -> bool:
    if not isinstance(payload, dict):
        return False
    if payload.get('ok') is True:
        return True
    status = str(payload.get('status') or '').lower()
    return status in ('ok', 'healthy', 'up', 'ready')


async def check_health(base_url: str, client=None) -> BossHunterHealth:
    base = validate_base_url(base_url)
    last = None
    for path in HEALTH_PATHS:
        try:
            payload = await _get(base, path, timeout=HEALTH_TIMEOUT, client=client)
        except ApiError as error:
            last = error
            if error.code == 'bosshunter_invalid_payload':
                continue
            raise
        if not _health_ok(payload):
            raise ApiError('bosshunter_invalid_payload', 400)
        version = payload.get('version') if isinstance(payload, dict) else None
        return BossHunterHealth(base_url=base, observed_at=datetime.now(timezone.utc),
                                version=str(version)[:120] if version else None)
    raise last or ApiError('bosshunter_unreachable', 502)


def _first(item: dict, *keys):
    for key in keys:
        value = item.get(key)
        if value not in (None, '', [], {}):
            return value
    return None


def _one_line(value) -> str:
    return ' '.join(str(value).split()) if value is not None else ''


def _text(value, limit=30_000) -> str:
    if value is None:
        return ''
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False) if not isinstance(value, list) else '\n'.join(
            _one_line(item) for item in value)
    return value.strip()[:limit]


def _cities(value) -> list[str]:
    if value is None:
        return []
    values = value if isinstance(value, list) else [value]
    result = []
    for item in values:
        text = _one_line(item.get('name') if isinstance(item, dict) else item)
        if text and text not in result:
            result.append(text[:120])
    return result[:5]


def _url(value) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text[:2048] if text.startswith(('http://', 'https://')) else None


def map_job(item) -> BossHunterJob | None:
    """Defensive alias mapping; missing fields stay empty, nothing is invented."""
    if not isinstance(item, dict):
        return None
    job_id = _first(item, 'source_job_id', 'job_id', 'jobId', 'encryptJobId', 'id')
    title = _first(item, 'title', 'job_title', 'jobTitle', 'name')
    if job_id in (None, '') or title in (None, ''):
        return None
    jd = _text(_first(item, 'jd', 'description', 'job_description', 'jobDescription',
                      'detail', 'raw_text'))
    responsibilities = _text(_first(item, 'responsibilities', 'duty', 'duties', 'description'))
    requirements = _text(_first(item, 'requirements', 'requirement', 'qualifications'))
    raw_text = jd or '\n'.join(part for part in (responsibilities, requirements) if part) or \
        json.dumps(item, ensure_ascii=False)[:30_000]
    return BossHunterJob(
        source_job_id=str(job_id)[:120], title=_one_line(title)[:500],
        company=_one_line(_first(item, 'company', 'company_name', 'companyName',
                                 'brand_name', 'brandName')) or None,
        cities=_cities(_first(item, 'city', 'cities', 'location', 'work_city', 'workCity')),
        recruitment_label=_one_line(_first(item, 'recruitment_label', 'job_type',
                                           'jobType', 'recruitment')) or None,
        responsibilities=responsibilities, requirements=requirements,
        raw_text=raw_text, source_url=_url(_first(item, 'source_url', 'url', 'job_url',
                                                  'jobUrl', 'link')))


def _rows(payload) -> list:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ('jobs', 'items', 'list', 'results'):
            if isinstance(payload.get(key), list):
                return payload[key]
        data = payload.get('data')
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for key in ('jobs', 'items', 'list', 'results'):
                if isinstance(data.get(key), list):
                    return data[key]
    return []


def _total(payload):
    if not isinstance(payload, dict):
        return None
    for holder in (payload, payload.get('data') if isinstance(payload.get('data'), dict) else {}):
        for key in ('total', 'total_count', 'count'):
            value = holder.get(key)
            if type(value) is int and value >= 0:
                return value
    return None


async def fetch_jobs(base_url: str, keyword: str, limit: int, client=None) -> BossHunterJobs:
    base = validate_base_url(base_url)
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError('limit_out_of_range')
    keyword = _one_line(keyword)[:80]
    payload = await _get(base, JOBS_PATH, timeout=JOBS_TIMEOUT, client=client,
                        params={'keyword': keyword, 'limit': limit})
    jobs, seen = [], set()
    for item in _rows(payload)[:MAX_ROWS]:
        job = map_job(item)
        if job is None or job.source_job_id in seen:
            continue
        seen.add(job.source_job_id)
        jobs.append(job)
        if len(jobs) >= limit:
            break
    return BossHunterJobs(base_url=base, keyword=keyword, limit=limit, total=_total(payload),
                          jobs=jobs, observed_at=datetime.now(timezone.utc))
