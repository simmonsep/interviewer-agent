"""Multi-stage training process: SQL-authoritative stage state over existing preparations.

One process belongs to one goal and owns an ordered list of stages with stable keys.
A stage attempt points at the existing preparation and the existing interview session;
nothing here duplicates an interview. Every transition runs in the caller's PostgreSQL
transaction with row locks, so a duplicate confirmation, a redelivered terminal event or
two concurrent requests all resolve to the same state instead of opening a second session.

Why PostgreSQL and not the in-memory coordinator: the stage terminal state is written by
the interview Worker in the same transaction that ends the session, and it must survive a
worker crash, a redelivered message and a page refresh. The existing preparation and
session tables already use this pattern; the process only adds the ordering on top.
"""
from interview_agent.career.repository import digest
from interview_agent.storage.auth import require_session
from interview_agent.storage.errors import ApiError

# Stable stage ids; display names are user-facing, assessment types are policy keys.
DEFAULT_STAGES = (
    ('tech-1', '一面 · 技术基础与项目', 'technical_basics',
     '岗位基础、个人贡献、实现细节与验证经历'),
    ('tech-2', '二面 · 技术深度与场景迁移', 'technical_depth',
     '用目标业务中的陌生场景检验实现、选型、异常和约束'),
    ('tech-3', '三面 · 业务综合面', 'business_judgement',
     '澄清业务目标、划上线边界、安排优先级、衡量价值'),
    ('hr', 'HR 面', 'hr', '求职动机、角色匹配、协作实例、到岗安排'),
)
OPEN = ('PENDING', 'READY')
FINISHED = ('COMPLETED', 'SKIPPED', 'STOPPED')

# What each stage type is allowed to examine. The policy is frozen into the plan and the
# session payload; the agent still chooses the actual question from its own pack.
STAGE_POLICY = {
    'technical_basics': {'focus': ['basics', 'project'], 'allow_project': True,
                         'carry_prior': True},
    'technical_depth': {'focus': ['depth', 'transfer'], 'allow_project': False,
                        'carry_prior': True},
    'business_judgement': {'focus': ['priority', 'tradeoff', 'collaboration'],
                           'allow_project': False, 'carry_prior': True},
    'hr': {'focus': ['motivation', 'fit', 'collaboration', 'availability'],
           'allow_project': False, 'carry_prior': False},
}


def policy_for(assessment_type):
    """The stage's frozen examination policy; unknown types get the narrowest one."""
    return STAGE_POLICY.get(assessment_type, {'focus': [], 'allow_project': False,
                                              'carry_prior': False})


def stage_view(row, attempts):
    current = attempts[-1] if attempts else None
    return {
        'id': str(row['id']), 'stage_key': row['stage_key'], 'ordinal': row['ordinal'],
        'display_name': row['display_name'], 'assessment_type': row['assessment_type'],
        'status': row['status'], 'stage_goal': row['stage_goal'], 'version': row['version'],
        'attempt_count': len(attempts),
        'current_attempt': current['attempt_no'] if current else None,
        'preparation_id': str(current['preparation_id']) if current and current['preparation_id'] else None,
        'session_id': str(current['session_id']) if current and current['session_id'] else None,
    }


def process_view(process, stages, attempts):
    by_stage = {}
    for attempt in attempts:
        by_stage.setdefault(attempt['stage_id'], []).append(attempt)
    views = [stage_view(stage, by_stage.get(stage['id'], [])) for stage in stages]
    current = next((item['stage_key'] for item in views
                    if item['status'] not in ('COMPLETED', 'SKIPPED')), None)
    return {
        'id': str(process['id']), 'goal_id': str(process['goal_id']),
        'application_id': str(process['application_id']) if process['application_id'] else None,
        'status': process['status'], 'template_version': process['template_version'],
        'history_policy': process['history_policy'], 'version': process['version'],
        'current_stage_key': current, 'stages': views,
    }


async def _attempts(conn, stage_ids):
    if not stage_ids:
        return []
    return await (await conn.execute(
        'SELECT * FROM app.interview_stage_attempt WHERE stage_id=ANY(%s::uuid[]) '
        'ORDER BY stage_id, attempt_no', (list(stage_ids),))).fetchall()


class MultiStageRepository:
    def __init__(self, pool, tracer=None):
        self.pool = pool
        self.tracer = tracer

    async def _process(self, conn, gid, user_id, *, lock=False):
        return await (await conn.execute(
            'SELECT * FROM app.interview_process WHERE goal_id=%s AND user_id=%s '
            'ORDER BY created_at DESC LIMIT 1' + (' FOR UPDATE' if lock else ''),
            (gid, user_id))).fetchone()

    async def _view(self, conn, process):
        stages = await (await conn.execute(
            'SELECT * FROM app.interview_process_stage WHERE process_id=%s ORDER BY ordinal',
            (process['id'],))).fetchall()
        return process_view(process, stages, await _attempts(conn, [s['id'] for s in stages]))

    async def create(self, principal, gid, key, value):
        async with self.pool.connection() as conn, conn.transaction():
            await require_session(conn, principal)
            goal = await (await conn.execute(
                'SELECT * FROM app.career_goals WHERE id=%s AND user_id=%s FOR UPDATE',
                (gid, principal.user_id))).fetchone()
            if not goal:
                raise ApiError('resource_unavailable', 404)
            hashed = digest({'goal_id': str(gid), 'body': value.model_dump(mode='json')})
            prior = await (await conn.execute(
                'SELECT * FROM app.interview_process WHERE goal_id=%s AND request_id=%s',
                (gid, key))).fetchone()
            if prior:
                if prior['request_hash'] != hashed:
                    raise ApiError('idempotency_conflict', 409)
                return await self._view(conn, prior), False
            if goal['version'] != value.expected_version or goal['status'] == 'CANCELLED':
                raise ApiError('version_conflict', 409)
            application = value.application_id
            if application:
                owned = await (await conn.execute(
                    'SELECT id FROM app.career_applications WHERE id=%s AND goal_id=%s',
                    (application, gid))).fetchone()
                if not owned:
                    raise ApiError('resource_unavailable', 404)
            process = await (await conn.execute(
                '''INSERT INTO app.interview_process(user_id,goal_id,application_id,history_policy,
                   request_id,request_hash) VALUES(%s,%s,%s,%s,%s,%s) RETURNING *''',
                (principal.user_id, gid, application, value.history_policy, key, hashed))).fetchone()
            template = list(DEFAULT_STAGES[:3]) + ([DEFAULT_STAGES[3]] if value.include_hr else [])
            for ordinal, (stage_key, name, kind, goal_text) in enumerate(template, 1):
                await conn.execute(
                    '''INSERT INTO app.interview_process_stage(process_id,stage_key,ordinal,display_name,
                       assessment_type,status,stage_goal) VALUES(%s,%s,%s,%s,%s,%s,%s)''',
                    (process['id'], stage_key, ordinal, name, kind,
                     'READY' if ordinal == 1 else 'PENDING', goal_text))
            return await self._view(conn, process), True

    async def current(self, principal, gid):
        async with self.pool.connection() as conn:
            await require_session(conn, principal)
            process = await self._process(conn, gid, principal.user_id)
            if not process:
                raise ApiError('resource_unavailable', 404)
            return await self._view(conn, process)

    async def review(self, principal, gid):
        """Per-stage results for the combined review (node 4 data source).

        Only stored rows are read: attempt -> session -> observation labels. Nothing here
        scores anything; the workbench groups by stage and shows what actually happened.
        """
        async with self.pool.connection() as conn:
            from interview_agent.interviews.stage_assessment import dimension_for, status as stage_status
            await require_session(conn, principal)
            process = await self._process(conn, gid, principal.user_id)
            if not process:
                raise ApiError('resource_unavailable', 404)
            stages = await (await conn.execute(
                'SELECT * FROM app.interview_process_stage WHERE process_id=%s ORDER BY ordinal',
                (process['id'],))).fetchall()
            attempts = await _attempts(conn, [stage['id'] for stage in stages])
            counts = {}
            items = {}
            supported = {}
            questions = {}
            session_ids = [attempt['session_id'] for attempt in attempts if attempt['session_id']]
            if session_ids:
                from interview_agent.interviews.stage_assessment import dimension_for, status as stage_status
                for row in await (await conn.execute(
                        "SELECT id, session_id, payload FROM app.career_interview_events "
                        "WHERE session_id=ANY(%s::uuid[]) AND kind='question' ORDER BY seq",
                        (session_ids,))).fetchall():
                    questions.setdefault(str(row['session_id']), []).append(
                        {'id': str(row['id']), **row['payload']})
                # A retracted (corrected) observation is history, not a result: the review
                # only counts what still stands.
                for row in await (await conn.execute(
                        "SELECT o.id, o.session_id, o.payload->>'label' AS label, "
                        "o.payload->>'summary' AS summary, "
                        "o.payload#>>'{stage_assessment,dimension}' AS dimension, "
                        "o.payload#>>'{stage_assessment,status}' AS status "
                        'FROM app.career_interview_observations o '
                        'WHERE o.session_id=ANY(%s::uuid[]) AND NOT EXISTS ('
                        '  SELECT 1 FROM app.career_interview_corrections c WHERE c.observation_id=o.id) '
                        'ORDER BY o.created_at, o.id',
                        (session_ids,))).fetchall():
                    key = str(row['session_id'])
                    counts.setdefault(key, {})[row['label']] = counts.setdefault(key, {}).get(row['label'], 0) + 1
                    items.setdefault(key, []).append({'id': str(row['id']), 'label': row['label'],
                                                      'summary': row['summary'],
                                                      'dimension': row['dimension'],
                                                      'status': row['status']})
                    if row['status'] == 'covered' and row['dimension']:
                        supported.setdefault(key, set()).add(row['dimension'])
            by_stage = {}
            for attempt in attempts:
                by_stage.setdefault(attempt['stage_id'], []).append(attempt)
            return {
                'id': str(process['id']), 'goal_id': str(process['goal_id']),
                'status': process['status'], 'template_version': process['template_version'],
                'history_policy': process['history_policy'],
                'stages': [{
                    'stage_key': stage['stage_key'], 'ordinal': stage['ordinal'],
                    'display_name': stage['display_name'],
                    'assessment_type': stage['assessment_type'], 'status': stage['status'],
                    'stage_goal': stage['stage_goal'],
                    'attempts': [{
                        'attempt_no': attempt['attempt_no'],
                        'preparation_id': str(attempt['preparation_id']) if attempt['preparation_id'] else None,
                        'session_id': str(attempt['session_id']) if attempt['session_id'] else None,
                        'status': attempt['status'],
                        'completed_at': attempt['completed_at'].isoformat() if attempt['completed_at'] else None,
                        'observations': counts.get(str(attempt['session_id']), {}),
                        'observation_items': items.get(str(attempt['session_id']), []),
                        'stage_dimensions': stage_status(
                            stage['assessment_type'],
                            asked={dimension_for(stage['assessment_type'], question,
                                                 questions.get(str(attempt['session_id']), []))
                                   for question in questions.get(str(attempt['session_id']), [])} - {None},
                            supported=supported.get(str(attempt['session_id']), set())),
                    } for attempt in by_stage.get(stage['id'], [])],
                } for stage in stages],
            }

    async def action(self, principal, gid, stage_key, value):
        async with self.pool.connection() as conn, conn.transaction():
            await require_session(conn, principal)
            process = await self._process(conn, gid, principal.user_id, lock=True)
            if not process:
                raise ApiError('resource_unavailable', 404)
            stage = await (await conn.execute(
                'SELECT * FROM app.interview_process_stage WHERE process_id=%s AND stage_key=%s FOR UPDATE',
                (process['id'], stage_key))).fetchone()
            if not stage:
                raise ApiError('resource_unavailable', 404)
            if value.action == 'skip':
                if stage['status'] == 'SKIPPED':
                    return await self._view(conn, process)  # idempotent repeat
                if process['version'] != value.expected_version:
                    raise ApiError('version_conflict', 409)
                if stage['status'] not in OPEN:
                    raise ApiError('stage_not_skippable', 409)
                await conn.execute(
                    "UPDATE app.interview_process_stage SET status='SKIPPED',version=version+1,"
                    'updated_at=clock_timestamp() WHERE id=%s', (stage['id'],))
                if stage['status'] == 'READY':
                    await conn.execute(
                        "UPDATE app.interview_process_stage SET status='READY',version=version+1,"
                        "updated_at=clock_timestamp() WHERE id=(SELECT id FROM app.interview_process_stage "
                        "WHERE process_id=%s AND status='PENDING' ORDER BY ordinal LIMIT 1)",
                        (process['id'],))
            else:
                if stage['status'] == 'READY':
                    return await self._view(conn, process)  # the same retest already applied
                if process['version'] != value.expected_version:
                    raise ApiError('version_conflict', 409)
                if stage['status'] not in FINISHED:
                    raise ApiError('stage_not_retestable', 409)
                await conn.execute(
                    "UPDATE app.interview_process_stage SET status='READY',version=version+1,"
                    'updated_at=clock_timestamp() WHERE id=%s', (stage['id'],))
            process = await (await conn.execute(
                "UPDATE app.interview_process SET status=CASE WHEN status='COMPLETED' THEN 'ACTIVE' "
                'ELSE status END, version=version+1, updated_at=clock_timestamp() '
                'WHERE id=%s RETURNING *', (process['id'],))).fetchone()
            return await self._view(conn, process)


# --- integration helpers, called inside the preparation/session transactions -------------

async def lock_stage(conn, process_id, stage_id, gid, user_id):
    """Validate a requested stage for a new preparation and return (stage, attempt_no)."""
    process = await (await conn.execute(
        'SELECT * FROM app.interview_process WHERE id=%s AND goal_id=%s AND user_id=%s FOR UPDATE',
        (process_id, gid, user_id))).fetchone()
    if not process:
        raise ApiError('resource_unavailable', 404)
    if process['status'] != 'ACTIVE':
        raise ApiError('process_not_active', 409)
    stage = await (await conn.execute(
        'SELECT * FROM app.interview_process_stage WHERE id=%s AND process_id=%s FOR UPDATE',
        (stage_id, process_id))).fetchone()
    if not stage:
        raise ApiError('resource_unavailable', 404)
    if stage['status'] == 'SKIPPED':
        raise ApiError('stage_skipped', 409)
    attempt_no = (await (await conn.execute(
        'SELECT coalesce(max(attempt_no),0)+1 AS n FROM app.interview_stage_attempt WHERE stage_id=%s',
        (stage_id,))).fetchone())['n']
    return stage, attempt_no


async def opened_attempt(conn, stage, preparation_id, attempt_no):
    """Link the new preparation to the stage; the attempt number is already on the row."""
    await conn.execute(
        'INSERT INTO app.interview_stage_attempt(stage_id,attempt_no,preparation_id) '
        'VALUES(%s,%s,%s)', (stage['id'], attempt_no, preparation_id))
    await conn.execute(
        "UPDATE app.interview_process_stage SET status='READY',version=version+1,"
        'updated_at=clock_timestamp() WHERE id=%s AND status IN (%s,%s)',
        (stage['id'], *OPEN))


async def attach_session(conn, preparation_id, session_id, stage_id):
    """The preparation opened its session: bind it to the attempt and mark the stage running."""
    if not stage_id:
        return
    await conn.execute(
        'UPDATE app.interview_stage_attempt SET session_id=%s '
        'WHERE preparation_id=%s AND session_id IS NULL', (session_id, preparation_id))
    await conn.execute(
        "UPDATE app.interview_process_stage SET status='IN_PROGRESS',version=version+1,"
        "updated_at=clock_timestamp() WHERE id=%s AND status IN ('READY','PENDING','STOPPED')",
        (stage_id,))


async def stage_terminal(conn, session_id, status, reason=None):
    """A session reached a terminal state: close its attempt and stage in the same transaction.

    A COMPLETED session (including a user stop - that is how a practice round ends) advances the
    process to the next stage; the attempt keeps the distinction: STOPPED for a user stop,
    COMPLETED otherwise. A failed or stale session leaves the stage STOPPED without advancing.
    Redelivery is a no-op because the attempt row is already terminal.
    """
    row = await (await conn.execute(
        '''SELECT a.id AS attempt_id, a.stage_id, a.status AS attempt_status, st.process_id
           FROM app.interview_stage_attempt a
           JOIN app.interview_process_stage st ON st.id=a.stage_id
           WHERE a.session_id=%s FOR UPDATE OF a, st''', (session_id,))).fetchone()
    if not row:
        return None
    # Works with tuple and dict cursors (the owner connection in tests is a tuple one).
    attempt_status = row['attempt_status'] if isinstance(row, dict) else row[2]
    attempt_id = row['attempt_id'] if isinstance(row, dict) else row[0]
    stage_id = row['stage_id'] if isinstance(row, dict) else row[1]
    process_id = row['process_id'] if isinstance(row, dict) else row[3]
    if attempt_status != 'ACTIVE':
        return None
    completed = status == 'COMPLETED'
    attempt_status = 'STOPPED' if reason == 'user_stop' else ('COMPLETED' if completed else 'STOPPED')
    await conn.execute(
        'UPDATE app.interview_stage_attempt SET status=%s,completed_at=clock_timestamp() WHERE id=%s',
        (attempt_status, attempt_id))
    await conn.execute(
        'UPDATE app.interview_process_stage SET status=%s,version=version+1,'
        'updated_at=clock_timestamp() WHERE id=%s',
        ('COMPLETED' if completed else 'STOPPED', stage_id))
    following = await (await conn.execute(
        "SELECT id FROM app.interview_process_stage WHERE process_id=%s AND status='PENDING' "
        'ORDER BY ordinal LIMIT 1 FOR UPDATE', (process_id,))).fetchone()
    if following:
        # A stopped stage also frees the next one: the user may continue or retest.
        following_id = following['id'] if isinstance(following, dict) else following[0]
        await conn.execute(
            "UPDATE app.interview_process_stage SET status='READY',version=version+1,"
            'updated_at=clock_timestamp() WHERE id=%s', (following_id,))
    elif completed:
        await conn.execute(
            "UPDATE app.interview_process SET status='COMPLETED',version=version+1,"
            'updated_at=clock_timestamp() WHERE id=%s', (process_id,))
    await conn.execute(
        'UPDATE app.interview_process SET version=version+1,updated_at=clock_timestamp() WHERE id=%s',
        (process_id,))
    return {'stage_id': str(stage_id), 'completed': completed}
