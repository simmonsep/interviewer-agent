"""Wire contracts for the multi-stage training process (node 1).

The process is a business identity over existing preparations and sessions; these
contracts only carry what the user decides. Stage order, stage goals and activity are
server-owned.
"""
from typing import Literal

from interview_agent.contracts.common import Contract, PositiveInt
from interview_agent.contracts.practice import UuidString


class CreateProcess(Contract):
    """Start a staged practice for an existing goal.

    ``expected_version`` is the goal version, the same optimistic check the
    preparation entry uses.
    """

    expected_version: PositiveInt
    history_policy: Literal['continuous', 'independent'] = 'continuous'
    # HR is an optional stage; the default template is 一面 → 二面 → 三面.
    include_hr: bool = False
    # Optional application the practice is tied to (real invitation). The simulation
    # progress never writes the application's own status.
    application_id: UuidString | None = None


class StageAction(Contract):
    """Skip a not-yet-started stage, or retest a finished one.

    ``expected_version`` is the process version; a stale tab is rejected like the
    preparation confirm.
    """

    expected_version: PositiveInt
    action: Literal['skip', 'retest']
    reason: str = ''
