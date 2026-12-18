"""Item 5: a written approval record is validated, not inferred from a chat line."""
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from interview_agent.billing.approval import LiveApproval, main

VALID = {
    'run_scope': 'holdout-B-first-evaluation',
    'arm': 'holdout-B',
    'profile': 'full',
    'http_cap': 44,
    'cny_cap': 1.0,
    'approved_by': 'maintainer',
    'approved_at': '2026-12-15T10:00:00+00:00',
    'source': 'chat authorization 2026-12-15',
}


def test_a_complete_approval_is_valid():
    approval = LiveApproval.model_validate(
        {**VALID, 'approved_at': datetime(2026, 12, 15, 10, tzinfo=timezone.utc)})
    assert approval.arm == 'holdout-B' and approval.http_cap == 44
    assert approval.approved_at == datetime(2026, 12, 15, 10, tzinfo=timezone.utc)


@pytest.mark.parametrize('missing', ['run_scope', 'http_cap', 'approved_by', 'approved_at', 'source'])
def test_every_field_is_required(missing):
    body = {key: value for key, value in VALID.items() if key != missing}
    with pytest.raises(ValidationError):
        LiveApproval.model_validate(body)


def test_a_cap_above_the_policy_is_refused():
    stamp = datetime(2026, 12, 15, 10, tzinfo=timezone.utc)
    with pytest.raises(ValidationError):
        LiveApproval.model_validate({**VALID, 'cny_cap': 2.5, 'approved_at': stamp})


def test_an_http_cap_above_the_interview_policy_is_refused():
    # The per-authorization interview fuse is the policy's max_http_attempts (72).
    stamp = datetime(2026, 12, 15, 10, tzinfo=timezone.utc)
    with pytest.raises(ValidationError):
        LiveApproval.model_validate({**VALID, 'http_cap': 400, 'approved_at': stamp})


def test_a_holdout_c_approval_is_valid():
    stamp = datetime(2026, 12, 15, 10, tzinfo=timezone.utc)
    approval = LiveApproval.model_validate(
        {**VALID, 'arm': 'holdout-C', 'approved_at': stamp})
    assert approval.arm == 'holdout-C' and approval.allow_search is False


def test_a_search_approval_is_refused():
    stamp = datetime(2026, 12, 15, 10, tzinfo=timezone.utc)
    with pytest.raises(ValidationError):
        LiveApproval.model_validate({**VALID, 'allow_search': True, 'approved_at': stamp})


def test_the_cli_prints_the_record(tmp_path, capsys):
    path = tmp_path / 'approval.json'
    path.write_text(__import__('json').dumps(VALID), encoding='utf-8')
    assert main([str(path)]) == 0
    assert '"http_cap": 44' in capsys.readouterr().out
