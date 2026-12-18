"""A written live-run approval record, kept separate from the ledger.

A chat message is not an approval artifact. The record names the run scope, the
arm, the profile, the HTTP and money caps, who approved it and when, and where
the approval came from. The validator refuses an incomplete record or one whose
caps exceed the policy:

    python -m interview_agent.billing.approval <file.json>

The ledger stays the only record of what was spent; this file is the consent.
"""
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, model_validator

from interview_agent.contracts.common import Contract

ARM = Literal['A', 'B', 'C', 'D', 'single', 'holdout-A', 'holdout-B', 'holdout-C']


class LiveApproval(Contract):
    run_scope: Annotated[str, Field(min_length=8, max_length=80)]
    arm: ARM
    profile: Literal['quick', 'full']
    http_cap: Annotated[int, Field(ge=1, le=400)]
    cny_cap: Annotated[float, Field(gt=0, le=2.0)]
    approved_by: Annotated[str, Field(min_length=1, max_length=80)]
    approved_at: datetime
    source: Annotated[str, Field(min_length=4, max_length=200)]
    # This project never approves a paid web search in a live run.
    allow_search: bool = False

    @model_validator(mode='after')
    def caps_within_policy(self):
        from .config import MAX_AUTHORIZED_NANO
        if int(round(self.cny_cap * 1_000_000_000)) > MAX_AUTHORIZED_NANO:
            raise ValueError('cap_above_policy')
        # The per-authorization interview fuse is the loaded interview policy's limit.
        from interview_agent.interviews.billing import default_interview_policy
        if self.http_cap > default_interview_policy().max_http_attempts:
            raise ValueError('http_cap_above_policy')
        if self.allow_search:
            raise ValueError('search_not_allowed')
        return self


def load(path):
    body = json.loads(Path(path).read_text(encoding='utf-8'))
    # The contract is strict, so a JSON timestamp is parsed before validation.
    if isinstance(body.get('approved_at'), str):
        body['approved_at'] = datetime.fromisoformat(body['approved_at'])
    return LiveApproval.model_validate(body)


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 1:
        raise SystemExit('usage: python -m interview_agent.billing.approval <file.json>')
    approval = load(arguments[0])
    print(json.dumps({'ok': True, 'arm': approval.arm, 'http_cap': approval.http_cap,
                      'cny_cap': approval.cny_cap}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
