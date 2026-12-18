"""Account-scoped reuse of verified public experience fragments (F07Z-199).

The source row is created only for a page that was actually read and delivered by the
experience connector. It is keyed by account, role, URL, page hash and excerpt hash, so the
same fragment fetched twice does not gain duplicate weight. Unused delivered fragments are kept:
the next preparation can read them without a new search.
"""
from datetime import datetime
from hashlib import sha256

from interview_agent.career.repository import digest
from interview_agent.connectors.interview_experiences import experience_wiki_topic
from interview_agent.question_banks.ranking import GENERIC, keywords

MAX_REUSE = 12


def topic_key(target_quote):
    """Stable reuse key: the pilot Wiki topic, otherwise the requirement's discriminative terms."""
    if not target_quote:
        return ''
    if key := experience_wiki_topic(target_quote):
        return key
    terms = sorted(keywords(target_quote) - GENERIC)
    return 'requirement-' + sha256('|'.join(terms).encode()).hexdigest()[:24] if terms else ''


def _fetched_at(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


async def save(conn, user_id, role, sources, *, target_quote=''):
    """Insert/refresh delivered public fragments; duplicates keep one row and one weight."""
    count = 0
    for source in sources or ():
        url = str(source.get('url') or '')
        excerpt = str(source.get('excerpt') or '')
        content = str(source.get('content_sha256') or '')
        source_id = str(source.get('id') or '')
        target = str(source.get('target_quote') or target_quote or '')
        if not (url and excerpt and source_id and len(content) == 64):
            continue
        key = topic_key(target)
        if not key:
            continue
        row = await (await conn.execute(
            '''INSERT INTO app.interview_public_sources
               (user_id,role,url,title,excerpt,target_quote,topic_key,content_sha256,
                excerpt_sha256,source_id,fetched_at,catalog_id,catalog_url,read_url,department)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (user_id,url,content_sha256,excerpt_sha256) DO UPDATE
               SET last_seen_at=clock_timestamp(), title=EXCLUDED.title,
                   target_quote=EXCLUDED.target_quote,
                   catalog_id=COALESCE(NULLIF(EXCLUDED.catalog_id,''), app.interview_public_sources.catalog_id),
                   catalog_url=COALESCE(NULLIF(EXCLUDED.catalog_url,''), app.interview_public_sources.catalog_url),
                   read_url=COALESCE(NULLIF(EXCLUDED.read_url,''), app.interview_public_sources.read_url)
               RETURNING id''',
            (user_id, role, url, str(source.get('title') or '')[:300], excerpt, target, key,
             content, digest(excerpt), source_id, _fetched_at(source.get('fetched_at')),
             str(source.get('catalog_id') or '')[:200], str(source.get('catalog_url') or '')[:2048],
             str(source.get('read_url') or '')[:2048], str(source.get('department') or '')[:120] or None),
        )).fetchone()
        count += int(bool(row))
    return count


async def load(conn, user_id, role, targets):
    """Active fragments for the current requirement keys; `targets` maps key -> current quote."""
    if not targets:
        return []
    rows = await (await conn.execute(
        '''SELECT url,title,excerpt,target_quote,topic_key,content_sha256,source_id,fetched_at,
                  catalog_id,catalog_url,read_url
           FROM app.interview_public_sources
           WHERE user_id=%s AND role=%s AND withdrawn_at IS NULL
             AND topic_key=ANY(%s::text[])
           ORDER BY last_seen_at DESC, id DESC LIMIT %s''',
        (user_id, role, sorted(targets), MAX_REUSE),
    )).fetchall()
    result = []
    for row in rows:
        result.append({
            'id': row['source_id'], 'title': row['title'], 'url': row['url'],
            'excerpt': row['excerpt'],
            'content_sha256': row['content_sha256'],
            'fetched_at': (row['fetched_at'].isoformat(timespec='seconds')
                           if row['fetched_at'] else ''),
            'target_quote': targets.get(row['topic_key'], row['target_quote']),
            'catalog_id': row['catalog_id'], 'catalog_url': row['catalog_url'],
            'read_url': row['read_url'],
        })
    return result


async def listing(conn, user_id, *, include_withdrawn=False):
    """Owner-visible public fragments, newest first; excerpt is a bounded preview."""
    rows = await (await conn.execute(
        '''SELECT id,title,url,excerpt,topic_key,fetched_at,withdrawn_at,
                  catalog_id,catalog_url,read_url
           FROM app.interview_public_sources
           WHERE user_id=%s''' + ('' if include_withdrawn else ' AND withdrawn_at IS NULL') +
        ' ORDER BY last_seen_at DESC, id DESC LIMIT 50',
        (user_id,),
    )).fetchall()
    return [{'id': str(row['id']), 'title': row['title'], 'url': row['url'],
             'excerpt': row['excerpt'][:600], 'topic_key': row['topic_key'],
             'fetched_at': (row['fetched_at'].isoformat(timespec='seconds')
                            if row['fetched_at'] else ''),
             'catalog_id': row['catalog_id'], 'catalog_url': row['catalog_url'],
             'read_url': row['read_url'],
             'withdrawn': bool(row['withdrawn_at'])} for row in rows]


async def frozen_version_current(conn, user_id, role, reference):
    """Check the specific stored passage version and hold it through the caller's SQL write."""
    row = await (await conn.execute(
        '''SELECT id FROM app.interview_public_sources
           WHERE user_id=%s AND role=%s AND source_id=%s AND url=%s AND content_sha256=%s
             AND excerpt_sha256=%s AND withdrawn_at IS NULL AND strpos(excerpt,%s)>0
           LIMIT 1 FOR SHARE''',
        (user_id, role, reference['id'], reference['url'], reference['content_sha256'],
         reference['frozen_excerpt_sha256'], reference.get('quote') or reference['excerpt']),
    )).fetchone()
    return row is not None


async def withdraw(conn, user_id, identity):
    """Withdraw one saved fragment (by row id or original connector source id)."""
    row = await (await conn.execute(
        '''UPDATE app.interview_public_sources SET withdrawn_at=clock_timestamp()
           WHERE user_id=%s AND withdrawn_at IS NULL AND (id::text=%s OR source_id=%s)
           RETURNING id''', (user_id, str(identity), str(identity)),
    )).fetchone()
    return bool(row)
