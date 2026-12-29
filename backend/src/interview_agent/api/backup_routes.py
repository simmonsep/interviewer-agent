"""Personal data backup: a redacted export and a rebinding, idempotent import.

Only the signed-in account's own rows leave, and only allowlisted columns: no
password hash, key, authorization, token, cookie, credential, model path or
system setting is ever selected. The import never trusts an owner id from the
file - every row is written under the current principal - and a row that already
exists (or whose parent is absent) is skipped, never overwritten.
"""
import json
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from interview_agent.api.dependencies import PrincipalDep, errors
from interview_agent.storage.errors import ApiError

SCHEMA_VERSION = 'workbench-backup-v1'
MAX_BACKUP_BYTES = 10 * 1024 * 1024

# Owner scopes: how a table is restricted to the current account.
OWNER_SQL = {
    'user': 'user_id = %(user)s',
    'goal': 'goal_id IN (SELECT id FROM app.career_goals WHERE user_id = %(user)s)',
    'session': ('session_id IN (SELECT s.id FROM app.career_interviews s '
                'JOIN app.career_goals g ON g.id = s.goal_id WHERE g.user_id = %(user)s)'),
    'bank': 'bank_id IN (SELECT id FROM app.question_banks WHERE user_id = %(user)s)',
}
OWNER_COLUMN = {'goals': 'user_id', 'banks': 'user_id', 'bank_imports': 'user_id',
                'public_sources': 'user_id', 'wiki_versions': 'user_id'}


def _section(group, key, table, columns, owner, order='id'):
    return {'group': group, 'key': key, 'table': table, 'columns': tuple(columns),
            'owner': owner, 'order': order}


SECTIONS = (
    # goals
    _section('goals', 'goals', 'career_goals',
             ('id', 'request_id', 'request_hash', 'version', 'revision', 'status', 'conditions',
              'jd_text', 'profile', 'action', 'model_requests', 'created_at', 'updated_at',
              'archived_at'), 'user'),
    # materials, in dependency order
    _section('materials', 'file_previews', 'career_material_file_previews',
             ('id', 'goal_id', 'goal_version', 'material_revision', 'request_id', 'request_hash',
              'filename', 'format', 'file_sha256', 'byte_length', 'body', 'content_sha256',
              'metadata', 'created_at'), 'goal'),
    _section('materials', 'sources', 'career_material_sources',
             ('id', 'goal_id', 'material_revision', 'request_id', 'request_hash', 'name', 'format',
              'body', 'content_sha256', 'created_at', 'file_preview_id',
              'clarification_context'), 'goal'),
    _section('materials', 'runs', 'career_material_runs',
             ('id', 'job_id', 'goal_id', 'goal_version', 'material_revision', 'request_id',
              'request_hash', 'input_payload', 'status', 'revision', 'attempt', 'fencing_token',
              'lease_until', 'dispatched_at', 'dispatch_count', 'model_requests', 'candidate',
              'result', 'error_code', 'origin', 'created_at'), 'goal'),
    _section('materials', 'confirmations', 'career_material_confirmations',
             ('id', 'goal_id', 'run_id', 'material_revision', 'request_id', 'request_hash',
              'created_at'), 'goal'),
    _section('materials', 'drafts', 'career_material_drafts',
             ('id', 'goal_id', 'run_id', 'version', 'goal_version', 'material_revision', 'payload',
              'markdown', 'created_at', 'parent_draft_id', 'request_id', 'request_hash',
              'origin'), 'goal'),
    _section('materials', 'facts', 'career_material_facts',
             ('id', 'goal_id', 'confirmation_id', 'source_id', 'kind', 'quote', 'start_char',
              'end_char', 'created_at'), 'goal'),
    _section('materials', 'state', 'career_material_state', ('goal_id', 'revision'), 'goal',
             order='goal_id'),
    # the user's own question banks (built-in defaults are not rows here)
    _section('question_banks', 'banks', 'question_banks',
             ('id', 'current_version', 'enabled', 'revision'), 'user'),
    _section('question_banks', 'imports', 'question_bank_imports',
             ('id', 'request_id', 'request_hash', 'document', 'content_sha256', 'created_at'),
             'user'),
    _section('question_banks', 'versions', 'question_bank_versions',
             ('bank_id', 'version', 'preview_id', 'document', 'content_sha256', 'request_id',
              'request_hash', 'created_at'), 'bank', order='bank_id,version'),
    # wiki
    _section('interview_wiki', 'public_sources', 'interview_public_sources',
             ('id', 'role', 'url', 'title', 'excerpt', 'target_quote', 'topic_key',
              'content_sha256', 'excerpt_sha256', 'source_id', 'fetched_at', 'first_seen_at',
              'last_seen_at', 'withdrawn_at', 'catalog_id', 'catalog_url', 'read_url',
              'department'), 'user'),
    _section('interview_wiki', 'versions', 'interview_wiki_versions',
             ('id', 'source_event_id', 'topic_key', 'version', 'status', 'content_sha256',
              'document', 'created_at', 'source_kind', 'source_public_id',
              'source_snapshot'), 'user'),
    # interview reviews (sessions first so the review rows keep their parents)
    _section('interview_reviews', 'sessions', 'career_interviews',
             ('id', 'goal_id', 'goal_version', 'material_revision', 'memory_revision',
              'request_id', 'request_hash', 'input_payload', 'version', 'revision', 'status',
              'question_count', 'model_requests', 'deadline_at', 'stop_reason', 'model_summary',
              'created_at'), 'goal'),
    _section('interview_reviews', 'events', 'career_interview_events',
             ('id', 'session_id', 'seq', 'kind', 'request_id', 'request_hash', 'payload',
              'created_at'), 'session', order='session_id,seq'),
    _section('interview_reviews', 'observations', 'career_interview_observations',
             ('id', 'goal_id', 'session_id', 'answer_id', 'payload', 'created_at'), 'goal'),
    _section('interview_reviews', 'corrections', 'career_interview_corrections',
             ('id', 'goal_id', 'observation_id', 'request_id', 'request_hash', 'reason',
              'created_at'), 'goal'),
)
BY_KEY = {(section['group'], section['key']): section for section in SECTIONS}
GROUPS = ('goals', 'materials', 'question_banks', 'interview_wiki', 'interview_reviews')


def _columns(section):
    return ', '.join(section['columns'])


async def _export_group(conn, user_id, group):
    rows = {}
    for section in (item for item in SECTIONS if item['group'] == group):
        query = (f'SELECT {_columns(section)} FROM app.{section["table"]} '
                 f'WHERE {OWNER_SQL[section["owner"]]} ORDER BY {section["order"]}')
        result = await (await conn.execute(query, {'user': user_id})).fetchall()
        rows[section['key']] = [{key: _json_value(value) for key, value in dict(row).items()}
                               for row in result]
    # Goals are one flat list; the other groups keep one list per asset family.
    return rows['goals'] if group == 'goals' else rows


def _json_value(value):
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _section_rows(document, section):
    group = document.get(section['group'])
    if group is None:
        return []
    if section['group'] == 'goals':
        return group
    return group.get(section['key']) or []


class BackupDocument(BaseModel):
    """Strict envelope: unknown top-level fields and unknown row columns are refused."""
    model_config = ConfigDict(extra='forbid')

    schema_version: Literal['workbench-backup-v1']
    exported_at: Annotated[str, Field(min_length=1, max_length=40)]
    counts: dict[str, int] = Field(default_factory=dict)
    goals: list[dict[str, Any]] = Field(default_factory=list)
    materials: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    question_banks: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    interview_wiki: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    interview_reviews: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)

    @field_validator('goals', 'materials', 'question_banks', 'interview_wiki',
                     'interview_reviews')
    @classmethod
    def bounded(cls, value):
        total = sum(len(rows) for rows in value.values()) if isinstance(value, dict) else len(value)
        if total > 20_000:
            raise ValueError('backup_rows_limit')
        return value

    @model_validator(mode='after')
    def rows_follow_the_allowlist(self):
        content = self.model_dump()
        for section in SECTIONS:
            allowed = set(section['columns'])
            for row in _section_rows(content, section):
                if not isinstance(row, dict):
                    raise ValueError(f'{section["key"]}: row must be an object')
                # An owner id in the file is never trusted or kept.
                received = {key for key in row if key != 'user_id'}
                if not received <= allowed:
                    raise ValueError(f'{section["key"]}: unknown columns '
                                     f'{sorted(received - allowed)[:3]}')
                if not received:
                    raise ValueError(f'{section["key"]}: empty row')
        return self


def routes():
    router = APIRouter(prefix='/api/account/backup')

    @router.get('/export', responses=errors(401))
    async def export(request: Request, user: PrincipalDep):
        async with request.app.state.pool.connection() as conn:
            document = {'schema_version': SCHEMA_VERSION,
                        'exported_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
            for group in GROUPS:
                document[group] = await _export_group(conn, user.user_id, group)
        counts = {}
        for section in SECTIONS:
            counts[f"{section['group']}.{section['key']}"] = len(_section_rows(document, section))
        document['counts'] = counts
        return document

    @router.post('/import', responses=errors(400, 401, 413))
    async def import_backup(request: Request, user: PrincipalDep):
        body = await request.body()
        if len(body) > MAX_BACKUP_BYTES:
            raise ApiError('backup_too_large', 413)
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise ApiError('backup_invalid_json', 400) from None
        try:
            document = BackupDocument.model_validate(payload)
        except ValueError:
            raise ApiError('backup_schema_invalid', 400) from None
        imported = skipped = 0
        details = {}
        async with request.app.state.pool.connection() as conn, conn.transaction():
            for section in SECTIONS:
                rows = _section_rows(document.model_dump(), section)
                columns = list(section['columns'])
                if section['key'] in OWNER_COLUMN:
                    columns = [OWNER_COLUMN[section['key']], *columns]
                placeholders = ', '.join(['%s'] * len(columns))
                statement = (f"INSERT INTO app.{section['table']} ({', '.join(columns)}) "
                             f"VALUES ({placeholders}) ON CONFLICT DO NOTHING")
                good = bad = 0
                failure = None
                for row in rows:
                    values = []
                    for column in columns:
                        if column == OWNER_COLUMN.get(section['key']):
                            values.append(user.user_id)  # rebound, never from the file
                        else:
                            value = row.get(column)
                            # JSON/JSONB columns arrive as parsed objects.
                            values.append(Jsonb(value) if isinstance(value, (dict, list)) else value)
                    try:
                        # A savepoint per row: a broken parent skips only this row.
                        async with conn.transaction():
                            cursor = await conn.execute(statement, values)
                            if cursor.rowcount:
                                good += 1
                            else:
                                bad += 1
                    except psycopg.Error as error:
                        bad += 1
                        failure = failure or (getattr(error, 'sqlstate', None)
                                              or type(error).__name__)
                imported += good
                skipped += bad
                details[f"{section['group']}.{section['key']}"] = {
                    'imported': good, 'skipped': bad,
                    **({'first_error': failure} if failure else {})}
        return {'schema_version': SCHEMA_VERSION, 'imported': imported, 'skipped': skipped,
                'details': details}

    return router
