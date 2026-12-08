"""A bounded MCP projection of one host-authorized, previously verified public passage."""

from hashlib import sha256

from pydantic import BaseModel, ConfigDict, Field

from interview_agent import observability
from interview_agent.career.repository import digest
from interview_agent.connectors.interview_experiences import PASSAGE_CHARS, post_url

READ_TOOL = 'read_frozen_evidence'
INDEX_LIMIT = 4


class FrozenPassage(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    id: str = Field(min_length=1, max_length=48)
    title: str = Field(max_length=300)
    url: str = Field(max_length=500)
    excerpt: str = Field(min_length=16, max_length=PASSAGE_CHARS)
    content_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


def envelope(source):
    passage = FrozenPassage.model_validate({key: source[key] for key in FrozenPassage.model_fields})
    if post_url(passage.url) != passage.url:
        raise ValueError('invalid_frozen_evidence_url')
    return {**passage.model_dump(), 'frozen_excerpt_sha256': digest(passage.excerpt)}


class FrozenEvidence:
    def __init__(self, catalog, experiences, active, tracer):
        self.catalog, self.experiences, self.active = catalog, experiences, active
        self.tracer = tracer if tracer is not None else observability.current()
        self.sources = {}
        self.attempted = False
        for source in list(experiences.sources.values())[:INDEX_LIMIT]:
            try:
                passage = envelope(source)
            except (ValueError, KeyError):
                continue
            self.sources[passage['id']] = passage

    def index(self):
        return [{'id': item['id'], 'title': item['title'][:80],
                 'target_quote': self.experiences.sources[item['id']].get('target_quote', '')[:80]}
                for item in self.sources.values()]

    async def read(self, evidence_id):
        from .mcp_client import McpCatalogError

        source = self.sources.get(evidence_id)
        if not source:
            return {'status': 'evidence_not_in_scope'}
        if self.attempted:
            return {'status': 'evidence_read_limit'}
        self.attempted = True
        if not await self.active(source):
            return {'status': 'evidence_unavailable'}
        try:
            resolved = await self.catalog.read_evidence(source)
        except McpCatalogError as error:
            self.tracer.record('planner.evidence_mcp', stage='planning', outcome='unavailable', reason_code=error.code)
            return {'status': 'evidence_unavailable'}
        self.experiences.sources[evidence_id]['frozen_excerpt_sha256'] = resolved['frozen_excerpt_sha256']
        self.experiences.delivered_source_ids.add(evidence_id)
        self.tracer.record('planner.evidence_mcp', stage='planning', outcome='delivered',
                           evidence_ids=[evidence_id])
        return {'status': 'retrieved', 'source': resolved}
