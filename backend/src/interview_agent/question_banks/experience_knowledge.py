"""Account-scoped projection of opted-in experience into normal interview candidates."""
from interview_agent.career.repository import digest
from .ranking import GENERIC, keywords, score_topic


MAX_SOURCES = 20
MAX_ITEMS_PER_SOURCE = 100
MAX_CANDIDATES = 6


def topics_for(candidates):
    return {
        item['id']: {
            'title': item['question'][:80], 'base': item['question'], 'url': '', 'reference': '',
            'probe': '', 'retest': '', 'has_reference': False,
            'saved_experience': {key: item[key] for key in ('preview_id', 'source_sha256', 'start', 'end', 'wording')},
        }
        for item in candidates
    }


async def retrieve(conn, user_id, role, target_text):
    from interview_agent.interviews.jd_coverage import JD_INPUT_CHAR_LIMIT, priority, requirements

    target_text = target_text[:JD_INPUT_CHAR_LIMIT]
    if not (query := keywords(target_text) - GENERIC):
        return []
    rows = await (await conn.execute(
        '''WITH latest AS (
               SELECT DISTINCT ON (p.source_sha256) p.id,p.source_sha256,p.source_text,p.result,p.created_at,
                      t.revision
               FROM app.interview_experience_previews p
               JOIN app.interview_experience_training_preferences t
                 ON (p.user_id,p.source_sha256)=(t.user_id,t.source_sha256)
               WHERE p.user_id=%s AND t.enabled
               ORDER BY p.source_sha256,p.created_at DESC,p.id DESC
           )
           SELECT p.*, i.result AS confirmation, i.preview_id AS confirmed_preview_id
           FROM latest p
           LEFT JOIN LATERAL (
               SELECT preview_id,result FROM app.interview_experience_imports
               WHERE user_id=%s AND source_sha256=p.source_sha256 ORDER BY created_at DESC,id DESC LIMIT 1
           ) i ON true
           ORDER BY p.created_at DESC,p.id DESC LIMIT %s''', (user_id, user_id, MAX_SOURCES),
    )).fetchall()
    if not rows:
        return []
    bank_ids = {ref['bank_id'] for row in rows if row['confirmation'] and row['confirmation']['role'] == role
                for ref in row['confirmation']['banks']}
    live = {}
    if bank_ids:
        live = {str(row['id']): row for row in await (await conn.execute(
            '''SELECT id,current_version,revision FROM app.question_banks
               WHERE user_id=%s AND enabled AND id=ANY(%s::uuid[])''', (user_id, sorted(bank_ids)),
        )).fetchall()}

    candidates = []
    for row in rows:
        confirmation = row['confirmation']
        if confirmation and confirmation['role'] != role:
            continue
        items = (confirmation or row['result'])['questions']
        for item in items[:MAX_ITEMS_PER_SOURCE]:
            ref = item.get('bank')
            bank = live.get(ref['bank_id']) if ref else None
            if ref and (bank is None or bank['current_version'] != ref['version']):
                continue
            if row['source_text'][item['start']:item['end']] != item['quote']:
                continue
            question = item['question']
            wording = item['kind']
            if question != item.get('original_question', question):
                wording = 'user_edited'
            elif question not in item['quote']:
                continue
            value = {
                'preview_id': str(row['confirmed_preview_id'] or row['id']), 'source_sha256': row['source_sha256'],
                'source_revision': row['revision'], 'start': item['start'], 'end': item['end'],
                'question': question, 'quote': item['quote'], 'wording': wording,
            }
            if ref:
                value['bank'] = {**ref, 'revision': bank['revision']}
            candidates.append({**value, 'id': 'exp-' + digest(value)[:32]})

    topics = topics_for(candidates)
    scores = {}
    for requirement in requirements(target_text, topics):
        for identity in requirement['candidates']:
            scores[identity] = priority(requirement)
    # The JD evaluator admits only core matches. Stable ordering breaks ties after specific overlap.
    ordered = sorted((item for item in candidates if item['id'] in scores), key=lambda item: (
        scores[item['id']], -score_topic(topics[item['id']], query),
        item['wording'] == 'user_edited',
    ))
    seen = set()
    selected = []
    for item in ordered:
        normalized = ' '.join(item['question'].casefold().rstrip('？?').split())
        if normalized in seen:
            continue
        seen.add(normalized)
        selected.append(item)
        if len(selected) == MAX_CANDIDATES:
            break
    return selected


async def still_usable(conn, user_id, candidates):
    expected = {item['source_sha256']: item['source_revision'] for item in candidates}
    if not expected:
        return True
    sources = await (await conn.execute(
        '''SELECT source_sha256,revision FROM app.interview_experience_training_preferences
           WHERE user_id=%s AND enabled AND source_sha256=ANY(%s::text[]) ORDER BY source_sha256 FOR SHARE''',
        (user_id, sorted(expected)),
    )).fetchall()
    if {item['source_sha256']: item['revision'] for item in sources} != expected:
        return False
    bank_refs = {item['bank']['bank_id']: (item['bank']['version'], item['bank']['revision'])
                 for item in candidates if item.get('bank')}
    if not bank_refs:
        return True
    banks = await (await conn.execute(
        '''SELECT id,current_version,revision FROM app.question_banks
           WHERE user_id=%s AND enabled AND id=ANY(%s::uuid[]) ORDER BY id FOR SHARE''',
        (user_id, sorted(bank_refs)),
    )).fetchall()
    return {str(item['id']): (item['current_version'], item['revision']) for item in banks} == bank_refs
