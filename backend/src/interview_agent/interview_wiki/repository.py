"""Keep sourced questions as reviewable Wiki versions."""
from psycopg.types.json import Jsonb

from interview_agent.career.repository import digest
from interview_agent.connectors.interview_experiences import post_url
from interview_agent.connectors.public_reference import CATALOG, wiki_reference_topic
from interview_agent.interview_wiki import MAX_PREPARATION_QUESTIONS
from interview_agent.question_banks.ranking import teaching_concepts
from interview_agent.storage.auth import require_session
from interview_agent.storage.errors import ApiError


def _reference_view(reference):
    # The original Planner anchor is not part of the review API. Catalog coordinates
    # from migration 054 remain readable when an older fragment omits them.
    projected = {key: value for key, value in reference.items() if key != 'target_quote'}
    for key in ('catalog_id', 'catalog_url', 'read_url'):
        projected[key] = str(projected.get(key) or '')
    return projected


def view(row):
    document = row['document']
    if reference := document.get('experience_reference'):
        document = {**document, 'experience_reference': _reference_view(reference)}
    return {
        'id': str(row['id']), 'topic_key': row['topic_key'], 'version': row['version'],
        'status': row['status'],
        'source_event_id': str(row['source_event_id']) if row.get('source_event_id') else None,
        'source_kind': row.get('source_kind') or 'question_event',
        'source_public_id': (str(row['source_public_id'])
                             if row.get('source_public_id') else None),
        'document': document,
    }


async def _lock_owner(conn, user_id):
    # Serialize additions and review per owner. The partial unique index is the final publish gate.
    await conn.execute('SELECT id FROM auth.users WHERE id=%s FOR NO KEY UPDATE', (user_id,))


def _passage_fingerprint(reference):
    return digest({'url': reference['url'], 'quote': reference['quote']})


async def _insert_version(conn, user_id, topic_key, fingerprint, document, *, event_id=None, public_id=None):
    """Caller holds the account lock while allocating the next version."""
    source_kind = 'public_source' if public_id else 'question_event'
    source_snapshot = Jsonb(document['experience_reference']) if public_id else None
    return await (await conn.execute('''
        INSERT INTO app.interview_wiki_versions
            (user_id,source_event_id,source_kind,source_public_id,source_snapshot,
             topic_key,version,content_sha256,document)
        SELECT %s,%s,%s,%s,%s,%s,COALESCE(max(version),0)+1,%s,%s
        FROM app.interview_wiki_versions WHERE user_id=%s AND topic_key=%s
        ON CONFLICT (user_id,topic_key,content_sha256) DO NOTHING
        RETURNING *
    ''', (user_id, event_id, source_kind, public_id, source_snapshot,
          topic_key, fingerprint, Jsonb(document), user_id, topic_key))).fetchone()


async def record_public_draft(conn, user_id, role, document, *, event_id=None):
    reference = document['experience_reference']
    url, quote = reference['url'], reference['quote']
    if not 16 <= len(quote) <= 240 or post_url(url) != url:
        return None
    await _lock_owner(conn, user_id)
    saved = await (await conn.execute('''
        SELECT id,topic_key FROM app.interview_public_sources
        WHERE user_id=%s AND role=%s AND source_id=%s AND url=%s
          AND content_sha256=%s AND strpos(excerpt,%s)>0 AND withdrawn_at IS NULL
        ORDER BY id LIMIT 1 FOR SHARE
    ''', (user_id, role, reference['id'], url, reference['content_sha256'], quote))).fetchone()
    if saved is None or not saved['topic_key']:
        return None
    return await _insert_version(conn, user_id, saved['topic_key'], _passage_fingerprint(reference), document,
                                 event_id=event_id, public_id=saved['id'])


def _question_document(item):
    return {
        'title': item['title'], 'question': item['base'], 'probe': item['probe'],
        'kind': item['generated']['kind'], 'difficulty': item['generated']['difficulty'],
    }


async def record_public_topic(conn, user_id, role, item, *, event_id=None):
    return await record_public_draft(conn, user_id, role, {
        **_question_document(item), 'experience_reference': item['experience_reference'],
    }, event_id=event_id)


async def record_used_question(conn, user_id, role, event_id, item):
    if item.get('wiki'):
        return
    experience = item.get('experience_reference')
    official = item.get('public_reference')
    if experience:
        await record_public_topic(conn, user_id, role, item, event_id=event_id)
        return
    if not official:
        return
    document = _question_document(item)
    topic_key = official['id']
    configured = CATALOG.get(topic_key)
    if not configured or configured.url != official['url']:
        return
    fingerprint = digest({**document, 'public_reference': {
        key: value for key, value in official.items() if key != 'fetched_at'}})
    await _lock_owner(conn, user_id)
    await _insert_version(conn, user_id, topic_key, fingerprint, {**document, 'public_reference': official},
                          event_id=event_id)


async def _source_available(conn, user_id, row):
    if row['source_kind'] == 'public_source':
        source = await (await conn.execute('''
            SELECT id FROM app.interview_public_sources
            WHERE id=%s AND user_id=%s AND withdrawn_at IS NULL FOR SHARE
        ''', (row['source_public_id'], user_id))).fetchone()
        return source is not None

    reference = row['document'].get('experience_reference')
    if not reference:
        return True
    # Older question-event entries may predate the source store. If stored copies exist,
    # at least one must still be usable for the exact cited passage.
    sources = await (await conn.execute('''
        SELECT withdrawn_at FROM app.interview_public_sources
        WHERE user_id=%s AND url=%s AND content_sha256=%s AND strpos(excerpt,%s)>0
        ORDER BY id FOR SHARE
    ''', (user_id, reference['url'], reference['content_sha256'], reference['quote']))).fetchall()
    return not sources or any(source['withdrawn_at'] is None for source in sources)


async def _concept_questions(conn, user_id, role, keys, coverage, limit):
    requirements = [(row, teaching_concepts(row['quote'])) for row in coverage
                    if row.get('importance') != 'optional']
    if not limit or not any(points for _, points in requirements):
        return []
    rows = await (await conn.execute('''
        SELECT w.*, s.target_quote AS source_target_quote
        FROM app.interview_wiki_versions w
        JOIN app.interview_public_sources s ON s.id=w.source_public_id AND s.user_id=w.user_id
        WHERE w.user_id=%s AND w.status='active' AND w.source_kind='public_source'
          AND s.role=%s AND s.withdrawn_at IS NULL AND NOT (w.topic_key=ANY(%s::text[]))
        ORDER BY w.created_at DESC, w.id DESC LIMIT 24
    ''', (user_id, role, keys))).fetchall()
    matches = []
    for row in rows:
        document = row['document']
        source_points = teaching_concepts(row['source_target_quote'])
        shared = source_points & teaching_concepts(f"{document['title']} {document['question']}")
        linked = [clause for clause, points in requirements if shared & points]
        if len(linked) == 1:
            matches.append((linked[0], row))
    order = {row['id']: index for index, row in enumerate(coverage)}
    return [
        _active_question(row, target_quote=clause['quote'], target_requirement_id=clause['id'])
        for clause, row in sorted(matches, key=lambda match: order[match[0]['id']])[:limit]
    ]


def _active_question(row, **anchor):
    return {**row['document'], 'target_quote': '', **anchor,
            'wiki': {'id': str(row['id']), 'version': row['version'], 'topic_key': row['topic_key']}}


async def active_questions(conn, user_id, role, keys, *, include_events, coverage=()):
    if not keys:
        return [], []
    rows = await (await conn.execute('''
        SELECT w.* FROM app.interview_wiki_versions w
        LEFT JOIN app.interview_public_sources s ON s.id=w.source_public_id AND s.user_id=w.user_id
        WHERE w.user_id=%s AND w.topic_key=ANY(%s::text[]) AND w.status='active'
          AND ((w.source_kind='question_event' AND %s) OR
               (w.source_kind='public_source' AND s.role=%s AND s.withdrawn_at IS NULL))
        ORDER BY array_position(%s::text[],w.topic_key)
    ''', (user_id, keys, include_events, role, keys))).fetchall()
    questions = []
    published_official_topics = []
    for row in rows:
        candidate = _active_question(row)
        official_topic = wiki_reference_topic(candidate)
        has_room = len(questions) < MAX_PREPARATION_QUESTIONS
        if (has_room or official_topic) and await _source_available(conn, user_id, row):
            if has_room:
                questions.append(candidate)
            if official_topic:
                published_official_topics.append(official_topic)
    questions.extend(await _concept_questions(conn, user_id, role, keys, coverage,
                                              MAX_PREPARATION_QUESTIONS - len(questions)))
    return questions, published_official_topics


async def versions_usable(conn, user_id, identities):
    # A newer publication archives this version. Explicit withdrawal invalidates future use.
    if not identities:
        return True
    ids = list(dict.fromkeys(identities))
    rows = await (await conn.execute('''
        SELECT * FROM app.interview_wiki_versions
        WHERE user_id=%s AND id=ANY(%s::uuid[]) AND status IN ('active','archived')
        ORDER BY id FOR SHARE
    ''', (user_id, ids))).fetchall()
    if len(rows) != len(ids):
        return False
    for row in rows:
        if not await _source_available(conn, user_id, row):
            return False
    return True


class WikiRepository:
    def __init__(self, pool):
        self.pool = pool

    async def create_from_public_source(self, principal, value):
        """Create a reviewable draft from a stored, verified fragment; no fake question event."""
        async with self.pool.connection() as conn, conn.transaction():
            await require_session(conn, principal)
            await _lock_owner(conn, principal.user_id)
            source = await (await conn.execute(
                '''SELECT id,url,title,excerpt,topic_key,content_sha256,source_id,fetched_at,
                          catalog_id,catalog_url,read_url
                   FROM app.interview_public_sources
                   WHERE id=%s AND user_id=%s AND withdrawn_at IS NULL FOR SHARE''',
                (value.source_id, principal.user_id))).fetchone()
            if source is None:
                raise ApiError('resource_unavailable', 404)
            if not source['topic_key'] or (not 16 <= len(value.quote) <= 240
                                           or value.quote not in source['excerpt']):
                raise ApiError('wiki_quote_not_in_source', 400)
            if post_url(source['url']) != source['url']:
                raise ApiError('wiki_source_unavailable', 400)
            reference = {
                'id': source['source_id'], 'title': source['title'], 'url': source['url'],
                'quote': value.quote, 'content_sha256': source['content_sha256'],
                'fetched_at': (source['fetched_at'].isoformat(timespec='seconds')
                               if source['fetched_at'] else ''),
                'catalog_id': source['catalog_id'], 'catalog_url': source['catalog_url'],
                'read_url': source['read_url'],
            }
            document = {
                'title': value.title, 'question': value.question, 'probe': value.probe,
                'kind': value.kind, 'difficulty': value.difficulty,
                'experience_reference': reference,
            }
            fingerprint = _passage_fingerprint(reference)
            existing = await (await conn.execute(
                '''SELECT * FROM app.interview_wiki_versions
                   WHERE user_id=%s AND topic_key=%s AND content_sha256=%s''',
                (principal.user_id, source['topic_key'], fingerprint))).fetchone()
            if existing is not None:
                return view(existing)
            row = await _insert_version(conn, principal.user_id, source['topic_key'], fingerprint, document,
                                        public_id=source['id'])
            return view(row)

    async def listing(self, principal):
        async with self.pool.connection() as conn, conn.transaction():
            await require_session(conn, principal)
            rows = await (await conn.execute('''
                SELECT * FROM app.interview_wiki_versions WHERE user_id=%s
                ORDER BY topic_key,version DESC
            ''', (principal.user_id,))).fetchall()
            return {'items': [view(row) for row in rows]}

    async def review(self, principal, identity, decision):
        async with self.pool.connection() as conn, conn.transaction():
            await require_session(conn, principal)
            await _lock_owner(conn, principal.user_id)
            row = await (await conn.execute('''
                SELECT * FROM app.interview_wiki_versions WHERE id=%s AND user_id=%s
            ''', (identity, principal.user_id))).fetchone()
            if row is None:
                raise ApiError('resource_unavailable', 404)
            status = 'withdrawn' if decision.action == 'withdraw' else 'active'
            if status == 'active' and not await _source_available(conn, principal.user_id, row):
                raise ApiError('wiki_source_withdrawn', 409)
            if row['status'] == status:
                return view(row)
            active = await (await conn.execute('''
                SELECT id FROM app.interview_wiki_versions
                WHERE user_id=%s AND topic_key=%s AND status='active'
            ''', (principal.user_id, row['topic_key']))).fetchone()
            active_id = str(active['id']) if active else None
            if active_id != decision.expected_active_id:
                raise ApiError('wiki_version_conflict', 409)
            if decision.action != 'withdraw':
                required = 'pending' if decision.action == 'publish' else 'archived'
                if row['status'] != required:
                    raise ApiError('wiki_version_not_reviewable', 409)
                if active:
                    await conn.execute("UPDATE app.interview_wiki_versions SET status='archived' WHERE id=%s",
                                       (active['id'],))
            updated = await (await conn.execute('''
                UPDATE app.interview_wiki_versions SET status=%s WHERE id=%s RETURNING *
            ''', (status, identity))).fetchone()
            return view(updated)
