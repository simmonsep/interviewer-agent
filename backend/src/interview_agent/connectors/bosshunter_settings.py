"""Loopback-only endpoint of a user-run BossHunter; stores no key and no cookie.

The connector talks to an independent program the user starts on their own
machine. Only the address is kept, next to the other connector settings.
"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field

from interview_agent.contracts.common import Contract
from interview_agent.desktop.agent_policy import _write
from interview_agent.storage.errors import ApiError

DEFAULT_BASE_URL = 'http://127.0.0.1:8686'
SETTINGS_NAME = 'bosshunter.json'
ALLOWED_HOSTS = ('127.0.0.1', 'localhost')


class BossHunterSettingsInput(Contract):
    base_url: str = Field(default=DEFAULT_BASE_URL, max_length=200)


def settings_path(policy_path: Path) -> Path:
    return policy_path.with_name(SETTINGS_NAME)


def validate_base_url(value: str) -> str:
    """Only a plain loopback http origin; everything else is refused with one stable code."""
    text = str(value or '').strip()
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise ApiError('bosshunter_endpoint_not_loopback', 400) from None
    if (parts.scheme != 'http' or (parts.hostname or '').lower() not in ALLOWED_HOSTS
            or parts.username or parts.password or parts.query or parts.fragment
            or parts.path not in ('', '/')
            or port is None or not 1 <= port <= 65535):
        raise ApiError('bosshunter_endpoint_not_loopback', 400)
    return f'http://{(parts.hostname or "").lower()}:{port}'


def load(path: Path) -> str:
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return DEFAULT_BASE_URL
    value = data.get('base_url') if isinstance(data, dict) else None
    try:
        return validate_base_url(value) if value else DEFAULT_BASE_URL
    except ApiError:
        return DEFAULT_BASE_URL


def view(path: Path) -> dict:
    return {'base_url': load(path), 'default_base_url': DEFAULT_BASE_URL,
            'loopback_only': True, 'stores_credentials': False}


def save(path: Path, value: BossHunterSettingsInput) -> str:
    base_url = validate_base_url(value.base_url)
    _write(Path(path), {'base_url': base_url})
    return base_url
