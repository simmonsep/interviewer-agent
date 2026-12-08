from typing import Annotated, Literal

from fastapi import APIRouter, Request
from pydantic import Field

from interview_agent.api.dependencies import PrincipalDep, errors
from interview_agent.contracts.common import Contract, PositiveInt
from interview_agent.contracts.practice import UuidString

from .repository import WikiRepository


class WikiSourceView(Contract):
    id: str
    title: str
    url: str
    quote: str
    content_sha256: str
    fetched_at: str
    # Migration 054 keeps the catalog entry and the page actually read next to the
    # original post. Older evidence predates them or stores empty strings.
    catalog_id: str = ''
    catalog_url: str = ''
    read_url: str = ''


class WikiDocumentView(Contract):
    title: str
    question: str
    probe: str
    kind: Literal['knowledge', 'scenario']
    difficulty: Literal['foundation', 'intermediate', 'advanced']
    public_reference: WikiSourceView | None = None
    experience_reference: WikiSourceView | None = None


class WikiVersionView(Contract):
    id: UuidString
    topic_key: str
    version: PositiveInt
    status: Literal['pending', 'active', 'archived', 'withdrawn']
    source_event_id: UuidString | None = None
    source_kind: Literal['question_event', 'public_source'] = 'question_event'
    source_public_id: UuidString | None = None
    document: WikiDocumentView


class WikiDraftCreate(Contract):
    source_id: UuidString
    title: Annotated[str, Field(min_length=1, max_length=80)]
    question: Annotated[str, Field(min_length=1, max_length=400)]
    probe: Annotated[str, Field(max_length=400)] = ''
    kind: Literal['knowledge', 'scenario'] = 'scenario'
    difficulty: Literal['foundation', 'intermediate', 'advanced'] = 'intermediate'
    quote: Annotated[str, Field(min_length=16, max_length=240)]


class WikiListView(Contract):
    items: list[WikiVersionView]


class WikiReview(Contract):
    action: Literal['publish', 'restore', 'withdraw']
    expected_active_id: UuidString | None


def routes():
    router = APIRouter(prefix='/api/runtime/interview-wiki')

    @router.get('', response_model=WikiListView, response_model_exclude_none=True, responses=errors(401))
    async def listing(request: Request, user: PrincipalDep):
        return await WikiRepository(request.app.state.pool).listing(user)

    @router.post('/drafts', response_model=WikiVersionView, response_model_exclude_none=True,
                 responses=errors(400, 401, 404, 409))
    async def create_draft(value: WikiDraftCreate, request: Request, user: PrincipalDep):
        return await WikiRepository(request.app.state.pool).create_from_public_source(user, value)

    @router.post('/{version_id}/review', response_model=WikiVersionView, response_model_exclude_none=True,
                 responses=errors(400, 401, 404, 409))
    async def review(version_id: UuidString, value: WikiReview, request: Request, user: PrincipalDep):
        return await WikiRepository(request.app.state.pool).review(user, version_id, value)

    return router
