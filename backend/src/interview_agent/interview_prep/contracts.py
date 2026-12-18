"""Wire contracts for the interview preparation workflow (S01).

The plan is frozen before the user sees it: `plan_sha256` is what the confirmation binds to,
so a stale tab cannot approve a plan the server no longer holds.
"""
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from interview_agent.contracts.common import Contract, PositiveInt
from interview_agent.contracts.practice import UuidString
from interview_agent.interviews.simulation import EXTENDED_MAX_QUESTIONS, FULL_MAX_QUESTIONS
from interview_agent.question_banks.contracts import BankRef

ResumeIndex = Annotated[int, Field(ge=0, le=7)]
PreferredTopic = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


class CreatePreparation(Contract):
    expected_version: PositiveInt
    # F07Z-166: the workbench no longer hard-codes a role; omitting it lets the server
    # resolve one deterministically from the goal's direction/selected job.
    role: Literal['java-backend', 'ai-application'] | None = None
    mode: Literal['interview', 'coaching'] = 'interview'
    # F07Z-167: 'full' is the 45-minute, 10-12 round simulation; the server owns its numbers.
    # Omitting it (old clients) or 'quick' keeps the caller's own max_questions/duration.
    profile: Literal['quick', 'full'] | None = None
    max_questions: Annotated[int, Field(ge=1, le=EXTENDED_MAX_QUESTIONS)] = 4
    duration_seconds: Annotated[int, Field(ge=60, le=3600)] = 1200
    draft_id: UuidString | None = None
    selected_snapshot_id: UuidString | None = None
    preferred_topics: Annotated[list[PreferredTopic], Field(max_length=6)] = []
    resume_item_indexes: Annotated[list[ResumeIndex], Field(max_length=6)] = []
    allow_project_questions: bool | None = None
    question_banks: Annotated[list[BankRef], Field(max_length=2)] = []
    experience_import_id: UuidString | None = None
    # F07Z-200: 'prefer' keeps role-pack supplements; 'only' freezes the selected experience as the
    # sole technical scope, so the session ends when its material is exhausted.
    experience_scope: Literal['prefer', 'only'] = 'prefer'
    # F07Z-166: omitting draft_id means "use the bound resume", so an explicit "no resume" needs
    # its own flag; both this repository and the session repository honour it.
    use_resume: bool = True
    # Multi-stage node 1: optional stage context. The server reads the process by account and
    # goal, so a client cannot address another user's process. Both are set together.
    process_id: UuidString | None = None
    stage_id: UuidString | None = None

    @model_validator(mode='after')
    def stage_scope(self):
        if (self.process_id is None) != (self.stage_id is None):
            raise ValueError('process_and_stage_together')
        return self

    @model_validator(mode='after')
    def resume_scope(self):
        if self.max_questions > FULL_MAX_QUESTIONS and self.profile != 'full':
            raise ValueError('extended_question_count_requires_full')
        if len({ref.bank_id for ref in self.question_banks}) != len(self.question_banks):
            raise ValueError('duplicate_bank_selection')
        if self.experience_import_id and self.question_banks:
            raise ValueError('experience_source_excludes_manual_banks')
        if self.experience_scope == 'only' and not self.experience_import_id:
            raise ValueError('experience_scope_requires_source')
        if len(set(self.resume_item_indexes)) != len(self.resume_item_indexes):
            raise ValueError('duplicate_resume_item')
        if self.resume_item_indexes and not self.draft_id:
            raise ValueError('resume_selection_requires_draft')
        if not self.use_resume and (self.draft_id or self.resume_item_indexes):
            raise ValueError('resume_excluded')
        if self.profile == 'full' and self.mode != 'interview':
            raise ValueError('full_requires_interview')
        if self.preferred_topics and (self.profile != 'full' or self.experience_scope == 'only'):
            raise ValueError('preferred_topics_require_full_jd')
        if len({topic.casefold() for topic in self.preferred_topics}) != len(self.preferred_topics):
            raise ValueError('duplicate_preferred_topic')
        return self


class ConfirmPreparation(Contract):
    expected_version: PositiveInt
    plan_sha256: Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
    decision: Literal['approve', 'reject']
    reason: Annotated[str, Field(max_length=200)] = ''
