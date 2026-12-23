"""Interview preparation: SQL-authoritative state, one row per preparation.

The row is both the business record and the attempt record (attempt/lease/fence) because a
preparation is short-lived: unlike a whole interview there is no second *runs table. Redis is
only a wake-up; every state transition here is fenced and idempotent.
"""
from psycopg.types.json import Jsonb

from interview_agent import observability
from interview_agent.career.repository import digest
from interview_agent.interview_wiki import frozen_questions
from interview_agent.interviews.simulation import resolved
from interview_agent.materials.repository import MaterialRepository
from interview_agent.storage.auth import require_session
from interview_agent.storage.errors import ApiError
from interview_agent.storage.operations import Claim, duration

ACTIVE = ('PENDING', 'RUNNING', 'WAITING_FOR_USER')
PREPARATION_LIMIT = 20


class PreparationNotConfirmed(Exception):
    """The graph tried to open a session without an approved, current decision."""


def canonical(value):
    import json
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def plan_sha256(plan):
    import hashlib
    return hashlib.sha256(canonical(plan).encode()).hexdigest()


def view(row):
    plan = row['plan']
    if plan and 'generated_questions' in plan:
        plan = dict(plan)
        if plan.pop('generated_questions'):
            plan['rationale'] = ('使用已审核的面试 Wiki 题目。' if plan.get('wiki_question_count')
                                 else '根据岗位要求准备补充题目。')
    if plan and 'jd_coverage' in plan:
        from interview_agent.interviews.jd_coverage import project
        plan = {**plan, 'jd_coverage': project(plan['jd_coverage'])}
        if plan.get('rationale') and not plan.get('generated_question_count') and not plan.get('wiki_question_count'):
            # F07Z-268: a JD plan that produced no new question must not read like a normal plan.
            plan['rationale'] = ('岗位要求已读取，但本轮没有补充出新题；本次主要使用已有题源。'
                                 if plan.get('generation_status') == 'degraded'
                                 else '根据岗位要求选择已有题目。')
    return {
        'id': str(row['id']), 'status': row['status'], 'goal_version': row['goal_version'],
        'version': row['version'], 'role': row['role'], 'mode': row['mode'],
        'profile': row.get('profile'),
        'max_questions': row['max_questions'], 'duration_seconds': row['duration_seconds'],
        'draft_id': str(row['draft_id']) if row['draft_id'] else None,
        'preferred_topics': (row['frozen'] or {}).get('preferred_topics', []),
        'use_resume': row['use_resume'],
        'experience_import_id': ((row['frozen'] or {}).get('experience_selection') or {}).get('import_id'),
        'experience_scope': ((row['frozen'] or {}).get('experience_selection') or {}).get('scope', 'prefer'),
        'experience_selected_questions': ((row['frozen'] or {}).get('experience_selection') or {}).get('selected_questions'),
        'experience_total_questions': ((row['frozen'] or {}).get('experience_selection') or {}).get('total_questions'),
        'plan': plan, 'plan_sha256': row['plan_sha256'], 'decision': row['decision'],
        'session_id': str(row['session_id']) if row['session_id'] else None,
        'frozen_memory': [{'id': item.get('id'), 'topic_id': item.get('topic_id'),
                           'label': item.get('label'), 'summary': str(item.get('summary') or '')[:200]}
                          for item in ((row['frozen'] or {}).get('memory') or [])][:24],
        'error_code': row['error_code'], 'attempt': row['attempt'],
        'created_at': row['created_at'].isoformat(),
    }


class PreparationRepository:
    def __init__(self, pool, tracer=None):
        self.pool = pool
        self.tracer = tracer if tracer is not None else observability.current()

    # ------------------------------------------------------------------ API surface

    async def _training_proposal(self, conn, goal):
        action = goal['action'] or {}
        if goal['status'] != 'WAITING_FOR_TOOL' or action.get('type') != 'prepare_training':
            return None
        step = await (await conn.execute(
            '''SELECT id,status,candidate FROM app.career_steps
               WHERE goal_id=%s AND goal_version=%s ORDER BY cycle DESC LIMIT 1''',
            (goal['id'], goal['version']))).fetchone()
        if step and step['status'] == 'SUCCEEDED' and step['candidate'] == action:
            return str(step['id'])
        return None

    async def create(self, principal, gid, key, value):
        async with self.pool.connection() as conn, conn.transaction():
            await require_session(conn, principal)
            pid, created = await self.create_at(conn, principal.user_id, gid, key, value)
        if created:
            self.tracer.record('preparation.created', stage='preparation', session_id=None,
                               outcome='created', goal_id=str(gid))
        return pid, created

    async def create_at(self, conn, user_id, gid, key, value):
        """Create a preparation inside a caller-owned transaction.

        F07Z-166: the career coordinator calls this while it already holds the goal row lock, so
        the proposal and the preparation commit together (no window where one exists without the
        other). Ownership/version checks are the same as the API path; only the transaction owner
        differs.
        """
        goal = await (await conn.execute(
            'SELECT * FROM app.career_goals WHERE id=%s AND user_id=%s FOR UPDATE',
            (gid, user_id))).fetchone()
        if not goal:
            raise ApiError('resource_unavailable', 404)
        body = value.model_dump(mode='json')
        # Keep the hash of requests created before this field existed.
        if value.use_resume:
            body.pop('use_resume', None)
        if value.draft_id is None:
            body.pop('draft_id')
        if value.selected_snapshot_id is None:
            body.pop('selected_snapshot_id')
        if not value.preferred_topics:
            body.pop('preferred_topics')
        if not value.resume_item_indexes:
            body.pop('resume_item_indexes')
        if value.allow_project_questions is None:
            body.pop('allow_project_questions')
        if not value.question_banks:
            body.pop('question_banks')
        if not value.experience_import_id:
            body.pop('experience_import_id')
        if value.experience_scope == 'prefer':
            body.pop('experience_scope', None)
        # Old clients never send these; keeping them out of the hash preserves old request ids.
        if value.process_id is None:
            body.pop('process_id', None)
            body.pop('stage_id', None)
        hashed = digest(body)
        prior = await (await conn.execute(
            'SELECT id,request_hash,draft_id,frozen FROM app.career_interview_preparations WHERE goal_id=%s AND request_id=%s',
            (gid, key))).fetchone()
        if prior:
            # Older rows hashed the resolved bound draft rather than the caller's original request.
            legacy_bound_hash = (
                digest({**body, 'draft_id':str(prior['draft_id'])})
                if not (prior['frozen'] or {}).get('preparation_intake') and prior['draft_id']
                and value.use_resume and value.draft_id is None else None
            )
            if prior['request_hash'] not in (hashed, legacy_bound_hash):
                raise ApiError('idempotency_conflict', 409)
            return str(prior['id']), False
        if goal['version'] != value.expected_version or goal['status'] == 'CANCELLED':
            raise ApiError('version_conflict', 409)
        stage = attempt_no = None
        if value.process_id:
            from interview_agent.multistage.repository import lock_stage
            stage, attempt_no = await lock_stage(
                conn, value.process_id, value.stage_id, gid, user_id)
            if value.profile == 'full':
                # Pre-check before creating: a full stage can need ~13 decisions.
                from interview_agent.interviews.billing import (default_interview_policy,
                                                                goal_request_limit)
                from interview_agent.interviews.simulation import FULL_MAX_QUESTIONS
                policy = default_interview_policy()
                reserve = 3 + (1 + FULL_MAX_QUESTIONS) * policy.max_operation_attempts
                if (goal.get('training_model_requests') or 0) + reserve >= goal_request_limit():
                    # The admission fuse rejects at >= limit, so "exactly enough" is not safe.
                    raise ApiError('model_budget_exhausted', 409)
        from interview_agent.question_banks.repository import BankRepository
        banks = BankRepository(self.pool)
        experience = (await banks._experience_import(conn, user_id, value.experience_import_id)
                      if value.experience_import_id else None)
        material_repo = MaterialRepository(self.pool)
        target = await material_repo._target(conn, goal)
        full_jd = (value.profile == 'full' and target['kind'] != 'direction'
                   and value.experience_scope != 'only')
        if value.preferred_topics and not full_jd:
            raise ApiError('preferred_topics_require_full_jd', 400)
        if value.role is None:
            fallback = (experience.role if experience else
                        'ai-application' if full_jd and not value.question_banks else None)
            value = value.model_copy(update={'role': await self._resolved_role(
                conn, goal, fallback=fallback)})
        if experience and experience.role != value.role:
            raise ApiError('experience_role_mismatch', 409)
        active = await (await conn.execute(
            "SELECT id FROM app.career_interview_preparations WHERE goal_id=%s AND status IN "
            "('PENDING','RUNNING','WAITING_FOR_USER') FOR UPDATE", (gid,))).fetchone()
        if active:
            raise ApiError('preparation_in_progress', 409)
        count = await (await conn.execute(
            'SELECT count(*) AS n FROM app.career_interview_preparations WHERE goal_id=%s', (gid,))).fetchone()
        if count['n'] >= PREPARATION_LIMIT:
            raise ApiError('preparation_limit', 409)
        material = await material_repo._state(conn, gid)
        if value.selected_snapshot_id and value.selected_snapshot_id != target.get('snapshot_id'):
            raise ApiError('context_changed', 409)
        bound_draft_id = None
        if value.use_resume and value.draft_id is None:
            from interview_agent.career.bindings import BindingRepository
            bound_draft_id = await BindingRepository(self.pool).selected_draft(conn, gid, goal['version'])
            if bound_draft_id:
                value = value.model_copy(update={'draft_id': bound_draft_id})
        if value.draft_id:
            draft = await (await conn.execute(
                'SELECT * FROM app.career_material_drafts WHERE id=%s AND goal_id=%s',
                (value.draft_id, gid))).fetchone()
            if not draft:
                raise ApiError('resource_unavailable', 404)
            if (draft['goal_version'] != goal['version'] or draft['material_revision'] != material['revision']
                    or (not bound_draft_id and digest(draft['payload']['target']) != digest(target))):
                raise ApiError('draft_stale', 409)
        selected = {'preparation_intake': {'target_sha256': digest(target), 'bound_draft_id': bound_draft_id}}
        # Node 2: one versioned business profile per goal and content, frozen with the
        # preparation so the session can be traced to exactly what the planner saw.
        from interview_agent.business_profile import (build as build_business_profile,
                                                      freeze as freeze_business_profile,
                                                      summary as business_profile_summary)
        business_sources = await (await conn.execute(
            'SELECT * FROM app.interview_public_sources WHERE user_id=%s AND role=%s '
            'AND withdrawn_at IS NULL ORDER BY last_seen_at DESC, id DESC LIMIT 20',
            (user_id, value.role))).fetchall()
        business_profile = await freeze_business_profile(
            conn, user_id, gid, build_business_profile(target, business_sources))
        selected['business_profile'] = {
            'id': str(business_profile['id']), 'version': business_profile['version'],
            'sha256': business_profile['content_sha256'],
            'summary': business_profile_summary(business_profile),
            # Bounded, source-carrying evidence for the planner; never the whole profile.
            'facts': [{key: fact.get(key) for key in ('id', 'scope', 'department', 'statement',
                                                     'source_url', 'source_row_id', 'source_kind',
                                                     'fetched_at')
                       if fact.get(key)}
                      for fact in business_profile['content']['facts'][:4]],
            'simulated': [item['statement'][:160]
                          for item in business_profile['content']['simulated'][:3]]}
        if stage:
            from interview_agent.multistage.repository import policy_for
            # Node 3: the stage assessment goal and its policy travel with the preparation.
            selected['stage'] = {
                'process_id': str(value.process_id), 'stage_id': str(value.stage_id),
                'stage_key': stage['stage_key'], 'assessment_type': stage['assessment_type'],
                'display_name': stage['display_name'], 'stage_goal': stage['stage_goal'],
                'policy': policy_for(stage['assessment_type']),
                'history_policy': (await (await conn.execute(
                    'SELECT history_policy FROM app.interview_process WHERE id=%s',
                    (value.process_id,))).fetchone())['history_policy']}
        if proposal := await self._training_proposal(conn, goal):
            selected['training_proposal_step_id'] = proposal
        if value.preferred_topics:
            selected['preferred_topics'] = value.preferred_topics
        if experience:
            target_text = target.get('requirements') or target.get('text') or target.get('direction') or ''
            source = await banks.experience_selection(conn, user_id, experience, target_text)
            selected['experience_selection'] = {**source, 'scope': value.experience_scope}
            selected['question_banks'] = [
                {key: bank[key] for key in ('bank_id', 'version')} for bank in source['banks']
            ]
        elif value.question_banks:
            await banks.resolve(conn, user_id, value.role, value.question_banks)
            selected['question_banks'] = body['question_banks']
        if value.allow_project_questions is not None:
            selected['allow_project_questions'] = value.allow_project_questions
        row = await (await conn.execute(
            '''INSERT INTO app.career_interview_preparations(goal_id,user_id,goal_version,material_revision,
               role,mode,profile,max_questions,duration_seconds,draft_id,use_resume,resume_item_indexes,request_id,request_hash,frozen,
               process_id,stage_id,stage_attempt)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *''',
            (gid, user_id, goal['version'], material['revision'], value.role, value.mode,
             value.profile, *resolved(value.profile, value.max_questions, value.duration_seconds),
             value.draft_id, value.use_resume,
             Jsonb(value.resume_item_indexes), key, hashed, Jsonb(selected) if selected else None,
             value.process_id, value.stage_id, attempt_no))).fetchone()
        if stage:
            from interview_agent.multistage.repository import opened_attempt
            await opened_attempt(conn, stage, row['id'], attempt_no)
        return str(row['id']), True

    async def get(self, principal, gid, pid):
        async with self.pool.connection() as conn, conn.transaction():
            await require_session(conn, principal)
            row = await self._locked(conn, gid, pid, principal.user_id)
            row = await self._refresh(conn, row)
            return view(row)

    async def current(self, principal, gid):
        """The goal's latest preparation, so a reload can resume it without a local id."""
        async with self.pool.connection() as conn, conn.transaction():
            await require_session(conn, principal)
            row = await (await conn.execute(
                '''SELECT * FROM app.career_interview_preparations
                    WHERE goal_id=%s AND user_id=%s
                    ORDER BY created_at DESC,id DESC LIMIT 1''',
                (gid, principal.user_id))).fetchone()
            if not row:
                raise ApiError('resource_unavailable', 404)
            row = await self._refresh(conn, row)
            return view(row)

    async def confirm(self, principal, gid, pid, key, value):
        async with self.pool.connection() as conn, conn.transaction():
            await require_session(conn, principal)
            row = await self._locked(conn, gid, pid, principal.user_id)
            row = await self._refresh(conn, row)
            hashed = digest([pid, value.model_dump(mode='json')])
            decision = row['decision'] or {}
            if decision:
                if decision.get('request_id') == key:
                    if decision.get('request_hash') != hashed:
                        raise ApiError('idempotency_conflict', 409)
                    return view(row)
                if decision.get('decision') != value.decision:
                    raise ApiError('preparation_already_decided', 409)
                return view(row)
            if row['status'] != 'WAITING_FOR_USER':
                if row['error_code'] == 'experience_source_changed':
                    return view(row)
                raise ApiError('preparation_not_awaiting_confirmation', 409)
            if row['version'] != value.expected_version:
                raise ApiError('version_conflict', 409)
            if value.plan_sha256 != row['plan_sha256']:
                raise ApiError('preparation_plan_changed', 409)
            status = 'PENDING' if value.decision == 'approve' else 'REJECTED'
            record = {'decision': value.decision, 'reason': value.reason, 'request_id': key,
                      'request_hash': hashed, 'plan_sha256': value.plan_sha256,
                      'decided_by': 'authenticated_user'}
            row = await (await conn.execute(
                '''UPDATE app.career_interview_preparations SET status=%s,decision=%s,version=version+1,
                   revision=revision+1,attempt=0,dispatched_at=NULL,lease_until=NULL,
                   fencing_token=fencing_token+1,updated_at=clock_timestamp() WHERE id=%s RETURNING *''',
                (status, Jsonb(record), pid))).fetchone()
        self.tracer.record('preparation.confirmed', stage='preparation', outcome=value.decision,
                           session_id=str(pid), goal_id=str(gid))
        return view(row)

    # ------------------------------------------------------------------ dispatch / worker

    async def pending_dispatch(self, recovery_seconds=5):
        async with self.pool.connection() as conn:
            return await (await conn.execute('''SELECT id AS outbox_id,id AS operation_id,id AS job_id,
                version AS resource_version FROM app.career_interview_preparations
                WHERE status IN ('PENDING','RUNNING')
                AND (status='PENDING' OR lease_until<=clock_timestamp())
                AND (dispatched_at IS NULL OR dispatched_at<=clock_timestamp()-(%s*interval '1 second'))
                ORDER BY created_at,id LIMIT 100''', (recovery_seconds,))).fetchall()

    async def mark_dispatched(self, identity):
        async with self.pool.connection() as conn:
            await conn.execute('UPDATE app.career_interview_preparations SET dispatched_at=clock_timestamp(),'
                               'dispatch_count=dispatch_count+1 WHERE id=%s', (identity,))

    def _blocked(self, message, code, prep_id=None):
        self.tracer.record('preparation.claim_blocked', stage='preparation', reason_code=code,
                           error_category=observability.category_of(code),
                           session_id=str(prep_id) if prep_id else None)

    async def claim(self, message, lease_seconds=30):
        duration(lease_seconds)
        async with self.pool.connection() as conn, conn.transaction():
            row = await (await conn.execute(
                'SELECT * FROM app.career_interview_preparations WHERE id=%s AND id=%s FOR UPDATE',
                (message.operation_id, message.job_id))).fetchone()
            if not row:
                self._blocked(message, 'run_unavailable')
                return None
            if row['version'] != message.resource_version or row['status'] not in ('PENDING', 'RUNNING'):
                self._blocked(message, 'session_not_runnable', row['id'])
                return None
            now = (await (await conn.execute('SELECT clock_timestamp() AS now')).fetchone())['now']
            if row['status'] == 'RUNNING' and row['lease_until'] and row['lease_until'] > now:
                self._blocked(message, 'lease_held', row['id'])
                return None
            if row['attempt'] >= 3:
                await self._finish(conn, row['id'], 'FAILED', 'attempt_limit')
                self._blocked(message, 'attempt_limit', row['id'])
                return None
            row = await (await conn.execute(
                '''UPDATE app.career_interview_preparations SET status='RUNNING',attempt=attempt+1,
                   fencing_token=fencing_token+1,lease_until=clock_timestamp()+(%s*interval '1 second'),
                   revision=revision+1,updated_at=clock_timestamp() WHERE id=%s
                   RETURNING attempt,fencing_token,user_id,goal_id''', (duration(lease_seconds), row['id']))).fetchone()
            return Claim(message, str(row['user_id']), str(row['goal_id']), row['attempt'],
                         row['fencing_token'], '', kind='interview_preparation')

    async def _owned(self, conn, claim):
        row = await (await conn.execute(
            'SELECT * FROM app.career_interview_preparations WHERE id=%s FOR UPDATE',
            (claim.message.operation_id,))).fetchone()
        if not row:
            return None
        now = (await (await conn.execute('SELECT clock_timestamp() AS now')).fetchone())['now']
        if (row['status'] != 'RUNNING' or row['attempt'] != claim.attempt
                or row['fencing_token'] != claim.fencing_token or row['version'] != claim.message.resource_version
                or not row['lease_until'] or row['lease_until'] <= now
                or str(row['user_id']) != claim.user_id or str(row['goal_id']) != claim.resource_id):
            return None
        return row

    async def heartbeat(self, claim, lease_seconds=30):
        duration(lease_seconds)
        async with self.pool.connection() as conn, conn.transaction():
            if not await self._owned(conn, claim):
                return False
            await conn.execute('UPDATE app.career_interview_preparations SET lease_until='
                               'clock_timestamp()+(%s*interval \'1 second\'),updated_at=clock_timestamp() '
                               'WHERE id=%s', (duration(lease_seconds), claim.message.operation_id))
            return True

    async def context(self, claim):
        async with self.pool.connection() as conn, conn.transaction():
            row = await self._owned(conn, claim)
            if not row:
                raise ValueError('preparation_claim_expired')
            return row

    async def approved_decision(self, claim):
        """Server-side truth for `start_interview`: an approved decision for the current plan."""
        row = await self.context(claim)
        decision = row['decision'] or {}
        if (decision.get('decision') != 'approve' or not row['plan_sha256']
                or decision.get('plan_sha256') != row['plan_sha256']):
            raise PreparationNotConfirmed('preparation_not_confirmed')
        return decision

    async def freeze(self, claim, frozen):
        """Persist what `load_inputs` froze. Idempotent: a retry writes the same snapshot."""
        async with self.pool.connection() as conn, conn.transaction():
            if not await self._owned(conn, claim):
                return False
            await conn.execute('UPDATE app.career_interview_preparations SET frozen=%s,revision=revision+1,'
                               'updated_at=clock_timestamp() WHERE id=%s', (Jsonb(frozen), claim.message.operation_id))
            return True

    async def admit_experience_search(self, claim):
        """Reserve the one search before sending it, including across lease recovery."""
        async with self.pool.connection() as conn, conn.transaction():
            row = await self._owned(conn, claim)
            frozen = (row or {}).get('frozen') or {}
            if not frozen.get('question_basis') or row['experience_search_admitted_at'] is not None:
                return False
            await conn.execute(
                'UPDATE app.career_interview_preparations SET experience_search_admitted_at=clock_timestamp(),'
                'revision=revision+1 WHERE id=%s',
                (claim.message.operation_id,))
            return True

    async def frozen_public_source_current(self, claim, reference):
        from interview_agent.question_banks.public_sources import frozen_version_current

        async with self.pool.connection() as conn, conn.transaction():
            row = await self._owned(conn, claim)
            return bool(row and await frozen_version_current(conn, row['user_id'], row['role'], reference))

    async def mark_waiting(self, claim, plan):
        async with self.pool.connection() as conn, conn.transaction():
            owned = await self._owned(conn, claim)
            if not owned:
                return False
            from interview_agent.question_banks.public_sources import frozen_version_current
            passages = [item.get('experience_reference') or {} for item in (plan or {}).get('generated_questions', ())]
            if suggestion := (plan or {}).get('wiki_suggestion'):
                passages.append(suggestion.get('experience_reference') or {})
            for reference in passages:
                if reference.get('frozen_excerpt_sha256') and not await frozen_version_current(
                        conn, owned['user_id'], owned['role'], reference):
                    await self._finish(conn, owned['id'], 'STALE', 'experience_source_changed')
                    return False
            if plan and plan.get('wiki_suggestion'):
                from interview_agent.interview_wiki.repository import record_public_draft
                plan = dict(plan)
                suggestion = plan.pop('wiki_suggestion')
                created = await record_public_draft(conn, owned['user_id'], owned['role'], suggestion)
                if created:
                    plan['wiki_draft_count'] = 1
            row = await (await conn.execute(
                '''UPDATE app.career_interview_preparations SET status='WAITING_FOR_USER',plan=%s,
                   plan_sha256=%s,lease_until=NULL,revision=revision+1,updated_at=clock_timestamp()
                   WHERE id=%s RETURNING id''', (Jsonb(plan), plan_sha256(plan), claim.message.operation_id))).fetchone()
        self.tracer.record('preparation.waiting', stage='preparation', session_id=str(row['id']))
        return True

    async def start_session(self, claim, session_id):
        async with self.pool.connection() as conn, conn.transaction():
            # Match create_at's lock order so a concurrent goal update can finish first.
            goal = await (await conn.execute(
                'SELECT id,version,status,action FROM app.career_goals WHERE id=%s AND user_id=%s FOR UPDATE',
                (claim.resource_id, claim.user_id))).fetchone()
            row = await self._owned(conn, claim)
            if not row:
                return False
            await conn.execute('''UPDATE app.career_interview_preparations SET status='SUCCEEDED',session_id=%s,
                lease_until=NULL,revision=revision+1,updated_at=clock_timestamp() WHERE id=%s''',
                               (session_id, claim.message.operation_id))
            from interview_agent.multistage.repository import attach_session
            await attach_session(conn, row['id'], session_id, row['stage_id'])
            proposal = (row['frozen'] or {}).get('training_proposal_step_id')
            if (proposal and goal and goal['version'] == row['goal_version']
                    and proposal == await self._training_proposal(conn, goal)):
                await conn.execute(
                    """UPDATE app.career_goals SET status='WAITING_FOR_USER',action=NULL,
                       revision=revision+1,updated_at=clock_timestamp() WHERE id=%s""",
                    (goal['id'],))
        self.tracer.record('preparation.started', stage='preparation', session_id=str(claim.message.operation_id))
        return True

    async def fail(self, claim, code, *, status='FAILED', detail=None):
        async with self.pool.connection() as conn, conn.transaction():
            if not await self._owned(conn, claim):
                return False
            await self._finish(conn, claim.message.operation_id, status, code, detail)
        self.tracer.record('preparation.failed', stage='preparation', reason_code=code,
                           error_category=observability.category_of(code), outcome=status)
        return True

    async def complete(self, claim):
        """The attempt ended without an exception: release the lease, keep the business status."""
        async with self.pool.connection() as conn, conn.transaction():
            row = await (await conn.execute(
                'SELECT attempt,fencing_token,version FROM app.career_interview_preparations WHERE id=%s FOR UPDATE',
                (claim.message.operation_id,))).fetchone()
            if (not row or row['attempt'] != claim.attempt or row['fencing_token'] != claim.fencing_token
                    or row['version'] != claim.message.resource_version):
                return False
            await conn.execute('UPDATE app.career_interview_preparations SET lease_until=NULL,'
                               'updated_at=clock_timestamp() WHERE id=%s', (claim.message.operation_id,))
            return True

    async def fail_attempt(self, claim):
        async with self.pool.connection() as conn, conn.transaction():
            if not await self._owned(conn, claim):
                return False
            if claim.attempt >= 3:
                await self._finish(conn, claim.message.operation_id, 'FAILED', 'worker_execution_failed')
            else:
                await conn.execute("UPDATE app.career_interview_preparations SET status='PENDING',"
                                   "lease_until=NULL,dispatched_at=NULL,error_code='worker_execution_failed',"
                                   "revision=revision+1,updated_at=clock_timestamp() WHERE id=%s",
                                   (claim.message.operation_id,))
            return True

    async def can_ack(self, message):
        async with self.pool.connection() as conn:
            row = await (await conn.execute(
                'SELECT status,version FROM app.career_interview_preparations WHERE id=%s',
                (message.operation_id,))).fetchone()
            return (row is None or row['version'] != message.resource_version
                    or row['status'] not in ('PENDING', 'RUNNING'))

    # ------------------------------------------------------------------ internals

    async def _resolved_role(self, conn, goal, *, fallback=None):
        """F07Z-166: one deterministic resolver, shared with the auto-prepared path."""
        from interview_agent.career.roles import resolve_role
        selected = await (await conn.execute(
            '''SELECT s.payload->>'title' AS title FROM app.career_job_selections sel
               JOIN app.career_job_snapshots s ON s.id=sel.snapshot_id
               WHERE sel.goal_id=%s AND sel.goal_version=%s''',
            (goal['id'], goal['version']))).fetchone()
        role = resolve_role(direction=(goal['conditions'] or {}).get('direction') or '',
                            title=(selected or {}).get('title') or '', message='', allow_general=True)
        if role is None and fallback is None:
            raise ApiError('role_required', 409)
        return role or fallback

    async def _locked(self, conn, gid, pid, user_id):
        row = await (await conn.execute(
            'SELECT * FROM app.career_interview_preparations WHERE id=%s AND goal_id=%s AND user_id=%s FOR UPDATE',
            (pid, gid, user_id))).fetchone()
        if not row:
            raise ApiError('resource_unavailable', 404)
        return row

    async def _refresh(self, conn, row):
        """Mark a preparation stale when its frozen context no longer matches the goal."""
        if row['status'] not in ACTIVE:
            return row
        goal = await (await conn.execute(
            'SELECT id,version,status,jd_text,conditions FROM app.career_goals WHERE id=%s', (row['goal_id'],))).fetchone()
        material = await MaterialRepository(self.pool)._state(conn, row['goal_id'])
        if (not goal or goal['status'] == 'CANCELLED' or goal['version'] != row['goal_version']
                or material['revision'] != row['material_revision']):
            return await self._finish(conn, row['id'], 'STALE', 'context_changed')
        if intake := (row['frozen'] or {}).get('preparation_intake'):
            target = await MaterialRepository(self.pool)._target(conn, goal)
            if digest(target) != intake['target_sha256']:
                return await self._finish(conn, row['id'], 'STALE', 'context_changed')
            if bound_draft_id := intake['bound_draft_id']:
                from interview_agent.career.bindings import BindingRepository
                if await BindingRepository(self.pool).selected_draft(conn, goal['id'], goal['version']) != bound_draft_id:
                    return await self._finish(conn, row['id'], 'STALE', 'context_changed')
        wiki = frozen_questions(row['frozen'] or {})
        if wiki:
            from interview_agent.interview_wiki.repository import versions_usable
            if not await versions_usable(conn, row['user_id'], [question['wiki']['id'] for question in wiki]):
                return await self._finish(conn, row['id'], 'STALE', 'wiki_source_withdrawn')
        if source := (row['frozen'] or {}).get('experience_selection'):
            from interview_agent.question_banks.repository import BankRepository
            if not await BankRepository(self.pool).experience_banks_current(conn, row['user_id'], source):
                return await self._finish(conn, row['id'], 'STALE', 'experience_source_changed')
        if candidates := (row['frozen'] or {}).get('saved_experiences'):
            from interview_agent.question_banks.experience_knowledge import still_usable
            if not await still_usable(conn, row['user_id'], candidates):
                return await self._finish(conn, row['id'], 'STALE', 'experience_source_changed')
        return row

    async def _finish(self, conn, pid, status, code=None, detail=None):
        return await (await conn.execute(
            '''UPDATE app.career_interview_preparations SET status=%s,error_code=%s,error_detail=%s,
               lease_until=NULL,fencing_token=fencing_token+1,revision=revision+1,updated_at=clock_timestamp()
               WHERE id=%s RETURNING *''',
            (status, code, Jsonb(detail) if detail is not None else None, pid))).fetchone()

    async def frozen_inputs(self, row):
        """Read the goal and material state, including the private planner's question basis."""
        from interview_agent.materials.repository import MaterialRepository as Materials
        from interview_agent.career.repository import digest
        from interview_agent.connectors.interview_experiences import search_target
        from interview_agent.connectors.public_reference import wiki_reference_topic
        from interview_agent.interview_wiki.repository import active_questions
        from interview_agent.interviews.jd_coverage import (
            JD_INPUT_CHAR_LIMIT, include_generated, job_description, official_reference_targets,
            preference_matches, priority, requirements,
        )
        from interview_agent.interviews.catalog import pack
        from interview_agent.question_banks.contracts import BankRef
        from interview_agent.question_banks.experience_knowledge import retrieve, topics_for
        from interview_agent.question_banks.public_sources import load as load_public_sources
        from interview_agent.question_banks.public_sources import topic_key as public_topic_key
        from interview_agent.question_banks.repository import BankRepository
        intake = row['frozen'] or {}
        bank_refs = [BankRef.model_validate(ref) for ref in intake.get('question_banks', [])]
        experience_only = (intake.get('experience_selection') or {}).get('scope') == 'only'
        role_pack = pack(row['role'])
        topics = role_pack['topics']
        saved_experiences = []
        async with self.pool.connection() as conn:
            goal = await (await conn.execute(
                'SELECT * FROM app.career_goals WHERE id=%s', (row['goal_id'],))).fetchone()
            target = await Materials(self.pool)._target(conn, goal)
            if (planned_intake := intake.get('preparation_intake')) and digest(target) != planned_intake['target_sha256']:
                raise ApiError('context_changed', 409)
            selection = None
            if target['kind'] == 'selected_job':
                selection = await (await conn.execute('''SELECT j.snapshot_id,j.carried_from_version,s.payload
                    FROM app.career_job_selections j JOIN app.career_job_snapshots s ON s.id=j.snapshot_id
                    WHERE j.goal_id=%s AND j.goal_version=%s AND j.snapshot_id=%s''',
                    (row['goal_id'], row['goal_version'], target['snapshot_id']))).fetchone()
                if selection is None:
                    raise ApiError('context_changed', 409)
            profile_full = row.get('profile') == 'full'
            target_text, target_truncated = job_description(target, selection['payload'] if selection and profile_full else None)
            if bank_refs:
                banks = BankRepository(self.pool)
                if (source := intake.get('experience_selection')) and not await banks.experience_banks_current(
                    conn, row['user_id'], source,
                ):
                    raise ApiError('experience_source_changed', 409)
                selected_pack, _ = await banks.resolve(conn, row['user_id'], row['role'], bank_refs)
                topics = {**selected_pack['topics'], **topics}
            else:
                saved_experiences = await retrieve(conn, row['user_id'], row['role'], target_text)
                topics = {**topics_for(saved_experiences), **topics}
            coverage = requirements(target_text, topics) if profile_full else []
            preferred_topics = intake.get('preferred_topics', [])
            unmatched_preferences = preference_matches(coverage, preferred_topics)
            targets = {}
            if not experience_only:
                for item in sorted(coverage, key=priority):
                    if key := public_topic_key(item['quote']):
                        targets.setdefault(key, item['quote'])
            stored_public = []
            if targets:
                stored_public = await load_public_sources(conn, row['user_id'], row['role'], targets)
            wiki = []
            published_wiki_reference_topics = []
            if row.get('profile') == 'full' and not experience_only:
                include_events = row['role'] == 'ai-application' and not row['draft_id']
                official_targets = {}
                if include_events:
                    for match in official_reference_targets(coverage, target_text):
                        official_targets.setdefault(match.topic_id, match)
                keys = list(dict.fromkeys([*official_targets, *targets]))
                wiki, published_wiki_reference_topics = await active_questions(
                    conn, row['user_id'], row['role'], keys, include_events=include_events,
                    coverage=sorted(coverage, key=priority))
                for question in wiki:
                    if question.get('target_requirement_id'):
                        continue  # A concept match already points to the current JD clause.
                    if match := official_targets.get(wiki_reference_topic(question)):
                        question['target_quote'] = match.quote
                        if match.requirement_id:
                            question['target_requirement_id'] = match.requirement_id
                    elif quote := targets.get(question['wiki']['topic_key']):
                        question['target_quote'] = quote
            draft = None
            if row['draft_id']:
                draft_row = await (await conn.execute(
                    'SELECT id,version,goal_version,material_revision,payload FROM app.career_material_drafts WHERE id=%s',
                    (row['draft_id'],))).fetchone()
                if draft_row:
                    draft = {'id': str(draft_row['id']), 'version': draft_row['version'],
                             'fact_count': len(draft_row['payload'].get('facts') or [])}
        if wiki:
            coverage = include_generated(coverage, wiki, target['kind'])
        jd_input_scope = None
        if row.get('profile') == 'full' and target['kind'] != 'direction':
            jd_input_scope = {
                'prepared_chars': len(target_text), 'char_limit': JD_INPUT_CHAR_LIMIT,
                'truncated': target_truncated,
            }
        # Keep private question excerpts bounded in the model view. The full selection stays local.
        relevant = {topic_id for row_coverage in coverage for topic_id in row_coverage['candidates']}
        private_examples = [topic['base'] for topic_id, topic in topics.items()
                            if topic_id in relevant and topic_id not in role_pack['topics']][:6]
        question_basis = ({
            'text': target_text, 'target_sha256': digest(target),
            'existing_questions': [topic['base'] for topic in role_pack['topics'].values()]
                                  + private_examples + [question['question'] for question in wiki],
            'known_questions': [topic[key] for topic in topics.values()
                                for key in ('base', 'probe') if topic.get(key)]
                               + [question[key] for question in wiki for key in ('question', 'probe')],
        } if row.get('profile') == 'full' and target_text else None)
        experience_search_required = bool(stored_public and search_target({
            'role': row['role'], 'question_basis': question_basis,
            'jd_coverage': coverage, 'stored_public_sources': stored_public,
        }))
        # Multi-stage: in continuous mode the planner may see a bounded, metadata-only list of
        # what earlier completed stages of this process observed. Independent mode gets none.
        stage_handoff = []
        stage = intake.get('stage') or {}
        if (stage.get('history_policy') == 'continuous' and stage.get('process_id')
                and (stage.get('policy') or {}).get('carry_prior', True)):
            # Only EARLIER stages of the same process and account may be inherited: a retest
            # of an early stage must not see a later stage's information.
            stage_handoff = [dict(item) for item in await (await conn.execute(
                '''SELECT o.payload->>'topic_id' AS topic_id, o.payload->>'label' AS label,
                          o.payload->>'summary' AS summary
                   FROM app.career_interview_observations o
                   JOIN app.career_interviews s ON s.id=o.session_id
                   JOIN app.interview_process_stage prior
                     ON prior.id = (s.input_payload#>>'{stage,stage_id}')::uuid
                   JOIN app.interview_process_stage here ON here.id = %s
                   WHERE s.goal_id=%s AND s.status='COMPLETED'
                     AND s.input_payload#>>'{stage,process_id}'=%s
                     AND prior.process_id = here.process_id
                     AND prior.ordinal < here.ordinal
                     AND NOT EXISTS(SELECT 1 FROM app.career_interview_corrections c
                                    WHERE c.observation_id=o.id)
                   ORDER BY o.created_at DESC, o.id DESC LIMIT 6''',
                (stage['stage_id'], row['goal_id'], stage['process_id']))).fetchall()]
        return {
            'goal_version': goal['version'], 'goal_status': goal['status'],
            # The planner may only cite topics from this role's frozen pack.
            'topic_order': [*(item['id'] for item in saved_experiences), *role_pack['topic_order']],
            **({'saved_experiences': saved_experiences} if saved_experiences else {}),
            **({'question_basis': question_basis} if question_basis else {}),
            **({'wiki_questions': wiki} if wiki else {}),
            **({'published_wiki_reference_topics': published_wiki_reference_topics}
               if published_wiki_reference_topics else {}),
            **({'jd_coverage': coverage} if coverage else {}),
            **({'stored_public_sources': stored_public} if stored_public else {}),
            **({'experience_search_required': experience_search_required} if stored_public else {}),
            **({'stage_handoff': stage_handoff} if stage_handoff else {}),
            **({'jd_input_scope': jd_input_scope} if jd_input_scope else {}),
            **({'preferred_topics': preferred_topics, 'unmatched_preferences': unmatched_preferences}
               if preferred_topics else {}),
            **{key: intake[key] for key in ('question_banks', 'allow_project_questions', 'experience_selection',
                                          'preparation_intake', 'training_proposal_step_id', 'business_profile',
                                          'stage')
               if key in intake},
            'material_revision': row['material_revision'],
            'target': {k: target[k] for k in ('kind',) if k in target}
                      | ({'title': target['title'][:120]} if target.get('title') else {})
                      | ({'direction': target['direction'][:120]} if target.get('direction') else {}),
            'draft': draft, 'resume_item_indexes': list(row['resume_item_indexes']),
            'use_resume': row['use_resume'],
            'selection': ({'snapshot_id': str(selection['snapshot_id']),
                           'carried_from_version': selection['carried_from_version']}
                          if selection else None),
            'role': row['role'], 'mode': row['mode'], 'profile': row.get('profile'),
            'max_questions': row['max_questions'],
            'duration_seconds': row['duration_seconds'],
        }
