"""Versioned company/department business profile for a preparation (node 2).

Inputs are the goal's frozen job target and the account's un-withdrawn public sources.
A source that names a department yields department facts; without one the profile falls
back to company scope; with no source at all only JD-derived, explicitly simulated
conditions remain. Every fact carries its source row, external source id, URL and an
evidence locator; an inference names the fact ids it rests on.

The profile is reference material for the planner, never instructions, and it is frozen
with the preparation so an opened session can be traced back to the exact version.
"""
import json
from hashlib import sha256

from psycopg.types.json import Jsonb

SCHEMA_VERSION = 'business-profile-v1'
MAX_EXCERPT = 200
MAX_SIMULATED = 5


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def digest(value):
    return sha256(canonical(value).encode('utf-8')).hexdigest()


def _requirement_lines(text):
    lines = [line.strip(' -•·\t') for line in (text or '').splitlines()]
    return [line for line in lines if len(line) >= 4][:MAX_SIMULATED]


def build(target, sources):
    """Deterministic profile content from the frozen target and public source rows."""
    facts, inferences, simulated = [], [], []
    title = (target.get('title') or '').strip()
    jd = (target.get('requirements') or target.get('text')
          or target.get('direction') or '')
    if title or jd:
        facts.append({
            'id': 'jd-1', 'scope': 'company', 'department': None,
            'statement': (title or '目标岗位') + ('：' + jd[:MAX_EXCERPT] if jd else ''),
            'source_kind': 'job_snapshot', 'source_row_id': None,
            'source_id': target.get('snapshot_id') or '',
            'source_url': target.get('source_url') or '',
            'evidence': {'field': 'requirements', 'content_sha256': target.get('content_sha256')},
            'fetched_at': None,
        })
    for source in sources:
        department = (source.get('department') or '').strip()
        facts.append({
            'id': f'src-{source["id"]}',
            'scope': 'department' if department else 'company',
            'department': department or None,
            'statement': (source.get('target_quote') or source.get('excerpt') or '')[:MAX_EXCERPT],
            'source_kind': 'public_source', 'source_row_id': str(source['id']),
            'source_id': source.get('source_id') or '',
            'source_url': source.get('url') or '',
            'evidence': {'field': 'excerpt', 'excerpt_sha256': source.get('excerpt_sha256')},
            'fetched_at': source['fetched_at'].isoformat() if source.get('fetched_at') else None,
        })
    department_facts = [fact for fact in facts if fact['scope'] == 'department']
    company_facts = [fact for fact in facts if fact['scope'] == 'company'
                     and fact['source_kind'] == 'public_source']
    if department_facts:
        inferences.append({'statement': '部门来源可用：按该部门业务准备，公司级事实作背景。',
                           'basis': [fact['id'] for fact in department_facts]})
    elif company_facts:
        inferences.append({'statement': '缺部门来源：回退到公司级场景。',
                           'basis': [fact['id'] for fact in company_facts]})
    else:
        for line in _requirement_lines(jd):
            simulated.append({
                'statement': f'模拟业务条件：围绕「{line}」构造场景',
                'basis': ['jd-1'], 'label': '模拟（非企业现状）', 'source': 'jd_only',
            })
    return {
        'schema_version': SCHEMA_VERSION,
        'target': {'title': title, 'snapshot_id': target.get('snapshot_id'),
                   'source_url': target.get('source_url')},
        'facts': facts, 'inferences': inferences, 'simulated': simulated,
    }


def summary(profile):
    """Short versioned summary for the preparation plan: counts plus one bounded excerpt."""
    content = profile['content']
    counts = (f"{profile['schema_version']}/v{profile['version']} "
              f"部门事实 {sum(1 for fact in content['facts'] if fact['scope'] == 'department')}、"
              f"公司事实 {sum(1 for fact in content['facts'] if fact['scope'] == 'company')}、"
              f"推断 {len(content['inferences'])}、模拟 {len(content['simulated'])}")
    lead = (next((fact for fact in content['facts'] if fact['scope'] == 'department'), None)
            or next((fact for fact in content['facts']
                     if fact['source_kind'] == 'public_source'), None))
    excerpt = f" · {lead['statement'][:120]}" if lead and lead.get('statement') else ''
    return f"{counts}{excerpt} ({profile['content_sha256'][:12]})"


async def freeze(conn, user_id, goal_id, content):
    """Store once per goal and content hash; identical content resolves to the same version."""
    hashed = digest(content)
    row = await (await conn.execute(
        'SELECT * FROM app.business_profile WHERE goal_id=%s AND content_sha256=%s',
        (goal_id, hashed))).fetchone()
    if row:
        return row
    # create_at already holds the goal row lock; this SELECT is re-entrant in the same transaction.
    await conn.execute('SELECT id FROM app.career_goals WHERE id=%s FOR UPDATE', (goal_id,))
    version = (await (await conn.execute(
        'SELECT coalesce(max(version),0)+1 AS n FROM app.business_profile WHERE goal_id=%s',
        (goal_id,))).fetchone())['n']
    return await (await conn.execute(
        '''INSERT INTO app.business_profile(goal_id,user_id,version,schema_version,content,content_sha256)
           VALUES(%s,%s,%s,%s,%s,%s) RETURNING *''',
        (goal_id, user_id, version, SCHEMA_VERSION, Jsonb(content), hashed))).fetchone()


async def references(conn, user_id, content):
    """Re-check every cited source by row id and account: current / withdrawn / missing."""
    ids = [fact['source_row_id'] for fact in content['facts'] if fact.get('source_row_id')]
    rows = {}
    if ids:
        for row in await (await conn.execute(
                'SELECT id,withdrawn_at FROM app.interview_public_sources '
                'WHERE user_id=%s AND id=ANY(%s::uuid[])', (user_id, ids))).fetchall():
            rows[str(row[0])] = row[1]
    result = []
    for fact in content['facts']:
        row_id = fact.get('source_row_id')
        if not row_id:
            continue
        withdrawn_at = rows.get(row_id, 'missing')
        result.append({'id': row_id, 'source_id': fact['source_id'], 'url': fact['source_url'],
                       'current': withdrawn_at is None,
                       'withdrawn': withdrawn_at is not None and withdrawn_at != 'missing',
                       'missing': withdrawn_at == 'missing'})
    return result
