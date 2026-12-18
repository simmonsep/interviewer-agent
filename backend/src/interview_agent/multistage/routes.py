"""Multi-stage process endpoints: create, read current, skip/retest one stage."""
from fastapi import APIRouter, Request, Response

from interview_agent.api.dependencies import IdempotencyKeyDep, PrincipalDep, errors
from interview_agent.contracts.practice import UuidString
from interview_agent.storage.errors import ApiError

from .contracts import CreateProcess, StageAction
from .repository import MultiStageRepository
from .views import ProcessReviewView, ProcessView


def routes():
    router = APIRouter(prefix='/api/career-goals')
    mount(router)
    return router


def mount(router):
    def repo(request):
        # The documented rollback: the entry closes, stored results stay readable through the
        # single-session endpoints.
        if not request.app.state.settings.multistage_enabled:
            raise ApiError('multistage_disabled', 404)
        return MultiStageRepository(request.app.state.pool)

    @router.post('/{goal_id}/interview-processes', response_model=ProcessView,
                 responses={202: {"model": ProcessView, "description": "first creation"},
                            **errors(400, 401, 404, 409)})
    async def create(goal_id: UuidString, value: CreateProcess, request: Request,
                     response: Response, user: PrincipalDep, key: IdempotencyKeyDep):
        view, created = await repo(request).create(user, goal_id, key, value)
        response.status_code = 202 if created else 200
        return view

    @router.get('/{goal_id}/interview-processes/current', response_model=ProcessView,
                responses=errors(401, 404))
    async def current(goal_id: UuidString, request: Request, user: PrincipalDep):
        return await repo(request).current(user, goal_id)

    @router.get('/{goal_id}/interview-processes/current/review', response_model=ProcessReviewView,
                responses=errors(401, 404))
    async def review(goal_id: UuidString, request: Request, user: PrincipalDep):
        return await repo(request).review(user, goal_id)

    @router.post('/{goal_id}/interview-processes/{stage_key}/action', response_model=ProcessView,
                 responses=errors(400, 401, 404, 409))
    async def action(goal_id: UuidString, stage_key: str, value: StageAction, request: Request,
                     user: PrincipalDep):
        return await repo(request).action(user, goal_id, stage_key, value)
