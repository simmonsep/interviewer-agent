"""Response shapes for the multi-stage process."""
from pydantic import BaseModel


class StageView(BaseModel):
    id: str
    stage_key: str
    ordinal: int
    display_name: str
    assessment_type: str
    status: str
    stage_goal: str | None = None
    version: int
    attempt_count: int = 0
    current_attempt: int | None = None
    preparation_id: str | None = None
    session_id: str | None = None


class ProcessView(BaseModel):
    id: str
    goal_id: str
    application_id: str | None = None
    status: str
    template_version: str
    history_policy: str
    version: int
    current_stage_key: str | None = None
    stages: list[StageView]


class StageAttemptView(BaseModel):
    attempt_no: int
    preparation_id: str | None = None
    session_id: str | None = None
    status: str
    completed_at: str | None = None
    observations: dict[str, int] = {}
    observation_items: list[dict] = []
    stage_dimensions: dict[str, str] = {}


class StageReviewView(BaseModel):
    stage_key: str
    ordinal: int
    display_name: str
    assessment_type: str
    status: str
    stage_goal: str | None = None
    attempts: list[StageAttemptView]


class ProcessReviewView(BaseModel):
    id: str
    goal_id: str
    status: str
    template_version: str
    history_policy: str
    stages: list[StageReviewView]
