from hashlib import sha256
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL
from psycopg.types.json import Jsonb
from interview_agent.storage.auth import require_session
from interview_agent.storage.errors import ApiError
from interview_agent.career.repository import digest
from .defaults import defaults,legacy_pack
from .contracts import BankDocument, PRIVATE_BANK_LIMIT, QUESTIONS_PER_BANK, normalized_document
from .experience_import import ExperienceImport, ExperienceImportList, ExperienceImportSummary, reviewed_questions
from .experience_preview import ExperiencePreview, SavedExperienceList, SavedExperienceSummary, extract_questions


def summary(bank):
    return {k:bank[k] for k in ('bank_id','version','origin','enabled','revision','content_sha256')}|{
        'name':bank['document']['name'],'item_count':len(bank['document']['items'])}


def experience_view(row):
    return ExperiencePreview(
        preview_id=str(row['id']), source_sha256=row['source_sha256'],
        source_text=row['source_text'],
        import_id=str(row['import_id']) if row.get('import_id') else None, **row['result'],
        use_for_training=bool(row.get('use_for_training')),
    )


def experience_import_view(row):
    return ExperienceImport(
        import_id=str(row['id']), preview_id=str(row['preview_id']),
        source_sha256=row['source_sha256'], source_text=row['source_text'], **row['result'],
    )


# Only server-created imports are queried through this projection. The owner is still bound
# by the caller, and the foreign key guarantees the preview belongs to the same account.
EXPERIENCE_IMPORT_SELECT = '''SELECT i.*, p.source_text FROM app.interview_experience_imports i
    JOIN app.interview_experience_previews p ON (p.id,p.user_id)=(i.preview_id,i.user_id)'''

EXPERIENCE_PREVIEW_SELECT = '''SELECT p.*, t.enabled AS use_for_training,
    (SELECT r.import_id FROM app.interview_experience_import_requests r
     WHERE r.preview_id=p.id AND r.user_id=p.user_id LIMIT 1) AS import_id
    FROM app.interview_experience_previews p
    LEFT JOIN app.interview_experience_training_preferences t
      ON (t.user_id,t.source_sha256)=(p.user_id,p.source_sha256)'''


class BankRepository:
    def __init__(self,pool):self.pool=pool

    async def _auth(self,conn,user,lock=False):
        await require_session(conn,user)
        if lock:await conn.execute('SELECT id FROM auth.users WHERE id=%s FOR UPDATE',(user.user_id,))

    async def _insert_preview(self, conn, user_id, key, document, content_hash):
        return await (await conn.execute(
            '''INSERT INTO app.question_bank_imports(user_id,request_id,request_hash,document,content_sha256)
               VALUES(%s,%s,%s,%s,%s) RETURNING *''',
            (user_id, key, content_hash, Jsonb(document), content_hash),
        )).fetchone()

    async def _require_bank_capacity(self, conn, user_id, new_banks):
        count = await (await conn.execute(
            'SELECT count(*) AS n FROM app.question_banks WHERE user_id=%s', (user_id,),
        )).fetchone()
        if count['n'] + new_banks > PRIVATE_BANK_LIMIT:
            raise ApiError('question_bank_limit', 409)

    async def _insert_bank(self, conn, user_id):
        return await (await conn.execute(
            'INSERT INTO app.question_banks(user_id,current_version) VALUES(%s,1) RETURNING *', (user_id,),
        )).fetchone()

    async def _insert_bank_version(self, conn, user_id, bank_id, version, preview, key, request_hash):
        await conn.execute(
            '''INSERT INTO app.question_bank_versions(bank_id,user_id,version,preview_id,document,content_sha256,request_id,request_hash)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s)''',
            (bank_id, user_id, version, preview['id'], Jsonb(preview['document']), preview['content_sha256'],
             key, request_hash),
        )

    async def preview(self,user,key,value):
        document=normalized_document(value.document);hashed=digest(document)
        async with self.pool.connection() as conn,conn.transaction():
            await self._auth(conn,user,True)
            row=await (await conn.execute('SELECT * FROM app.question_bank_imports WHERE user_id=%s AND request_id=%s',(user.user_id,key))).fetchone()
            if row:
                if row['request_hash']!=hashed:raise ApiError('idempotency_conflict',409)
                return self.preview_view(row),False
            count=await (await conn.execute('SELECT count(*) AS n FROM app.question_bank_imports WHERE user_id=%s',(user.user_id,))).fetchone()
            if count['n']>=100:raise ApiError('question_bank_preview_limit',409)
            row=await self._insert_preview(conn,user.user_id,key,document,hashed)
            return self.preview_view(row),True

    def preview_view(self,row):
        return {'preview_id':str(row['id']),'document':row['document'],'content_sha256':row['content_sha256'],
                'requires_confirmation':True,'items_without_reference':[i['item_id'] for i in row['document']['items'] if not i['reference']],
                'choice_items_without_key':[i['item_id'] for i in row['document']['items'] if i['kind'] in ('single_choice','multiple_choice') and not i['correct_option_ids']],
                'programming_items_require_validation':[i['item_id'] for i in row['document']['items'] if i['kind']=='java_programming'],
                'review':'user_content_not_verified','scope':'declared_question_resources_not_execution_permission'}

    async def get_preview(self,user,identity):
        async with self.pool.connection() as conn,conn.transaction():
            await self._auth(conn,user)
            row=await (await conn.execute('SELECT * FROM app.question_bank_imports WHERE id=%s AND user_id=%s',(identity,user.user_id))).fetchone()
            if not row:raise ApiError('resource_unavailable',404)
            return self.preview_view(row)

    async def preview_experience(self, user, key, value):
        source_text = value.source_text
        source_hash = sha256(source_text.encode('utf-8')).hexdigest()
        async with self.pool.connection() as conn, conn.transaction():
            await self._auth(conn, user, True)
            row = await (await conn.execute(
                EXPERIENCE_PREVIEW_SELECT + ' WHERE p.user_id=%s AND p.request_id=%s',
                (user.user_id, key),
            )).fetchone()
            if row:
                if (row['source_sha256'] != source_hash
                        or row['request_training_enabled'] != value.use_for_training):
                    raise ApiError('idempotency_conflict', 409)
                return experience_view(row), False
            count = await (await conn.execute(
                'SELECT count(*) AS n FROM app.interview_experience_previews WHERE user_id=%s', (user.user_id,),
            )).fetchone()
            if count['n'] >= 100:
                raise ApiError('experience_preview_limit', 409)
            row = await (await conn.execute(
                '''INSERT INTO app.interview_experience_previews
                      (user_id, request_id, source_sha256, source_text, result, request_training_enabled)
                   VALUES (%s,%s,%s,%s,%s,%s) RETURNING *''',
                (user.user_id, key, source_hash, source_text, Jsonb(extract_questions(source_text)),
                 value.use_for_training),
            )).fetchone()
            if value.use_for_training:
                await conn.execute(
                    '''INSERT INTO app.interview_experience_training_preferences(user_id,source_sha256,enabled)
                       VALUES(%s,%s,true) ON CONFLICT(user_id,source_sha256) DO NOTHING''',
                    (user.user_id, source_hash),
                )
            stored = await (await conn.execute(
                EXPERIENCE_PREVIEW_SELECT + ' WHERE p.id=%s AND p.user_id=%s', (row['id'], user.user_id),
            )).fetchone()
            return experience_view(stored), True

    async def get_experience_preview(self, user, preview_id=None):
        async with self.pool.connection() as conn, conn.transaction():
            await self._auth(conn, user)
            row = await (await conn.execute(
                EXPERIENCE_PREVIEW_SELECT + ''' WHERE p.user_id=%s AND (%s::uuid IS NULL OR p.id=%s)
                   ORDER BY p.created_at DESC, p.id DESC LIMIT 1''',
                (user.user_id, preview_id, preview_id),
            )).fetchone()
            if row:
                return experience_view(row)
            if preview_id is not None:
                raise ApiError('resource_unavailable', 404)

    async def set_experience_training(self, user, preview_id, enabled):
        async with self.pool.connection() as conn, conn.transaction():
            await self._auth(conn, user, True)
            source = await (await conn.execute(
                'SELECT source_sha256 FROM app.interview_experience_previews WHERE user_id=%s AND id=%s',
                (user.user_id, preview_id),
            )).fetchone()
            if not source:
                raise ApiError('resource_unavailable', 404)
            await conn.execute(
                '''INSERT INTO app.interview_experience_training_preferences AS current(user_id,source_sha256,enabled)
                   VALUES(%s,%s,%s) ON CONFLICT(user_id,source_sha256) DO UPDATE
                   SET enabled=excluded.enabled,revision=current.revision+1 WHERE current.enabled<>excluded.enabled''',
                (user.user_id, source['source_sha256'], enabled),
            )
            row = await (await conn.execute(
                EXPERIENCE_PREVIEW_SELECT + ' WHERE p.user_id=%s AND p.id=%s', (user.user_id, preview_id),
            )).fetchone()
            return experience_view(row)

    async def list_saved_experiences(self, user):
        async with self.pool.connection() as conn, conn.transaction():
            await self._auth(conn, user)
            rows = await (await conn.execute(
                '''SELECT * FROM (
                   SELECT DISTINCT ON (p.source_sha256) p.id,p.created_at,
                          left(p.result->'questions'->0->>'question',60) AS label,
                          jsonb_array_length(p.result->'questions') AS question_count,
                          coalesce(t.enabled,false) AS use_for_training
                   FROM app.interview_experience_previews p
                   LEFT JOIN app.interview_experience_training_preferences t
                     ON (t.user_id,t.source_sha256)=(p.user_id,p.source_sha256)
                   WHERE p.user_id=%s
                   ORDER BY p.source_sha256,p.created_at DESC,p.id DESC
                   ) saved ORDER BY created_at DESC,id DESC''', (user.user_id,),
            )).fetchall()
            return SavedExperienceList(items=[
                SavedExperienceSummary(preview_id=str(row['id']), label=row['label'] or '未识别出候选题',
                                       question_count=row['question_count'], use_for_training=row['use_for_training'])
                for row in rows
            ])

    async def commit_experience(self, user, preview_id, key, value):
        user_id = user.user_id
        preview_id = str(UUID(preview_id))
        request_hash = digest({
            'preview_id': preview_id, 'source_sha256': value.source_sha256, 'role': value.role,
            'questions': [item.model_dump() for item in sorted(value.questions, key=lambda item: item.start)],
        })
        async with self.pool.connection() as conn, conn.transaction():
            await self._auth(conn, user, True)
            replay = await (await conn.execute(
                '''SELECT import_id, request_hash FROM app.interview_experience_import_requests
                   WHERE user_id=%s AND request_id=%s''', (user_id, key),
            )).fetchone()
            if replay:
                if replay['request_hash'] != request_hash:
                    raise ApiError('idempotency_conflict', 409)
                return await self._experience_import(conn, user_id, replay['import_id']), False
            preview = await (await conn.execute(
                'SELECT * FROM app.interview_experience_previews WHERE user_id=%s AND id=%s',
                (user_id, preview_id),
            )).fetchone()
            if not preview:
                raise ApiError('resource_unavailable', 404)
            if preview['source_sha256'] != value.source_sha256:
                raise ApiError('experience_preview_changed', 409)

            reviewed = reviewed_questions(preview, value)
            selection_hash = digest({'role': value.role, 'items': [
                {'start': original['start'], 'question': item.question} for original, item in reviewed
            ]})
            confirmed = await (await conn.execute(
                '''SELECT i.id, i.selection_sha256 FROM app.interview_experience_import_requests r
                   JOIN app.interview_experience_imports i ON (i.id,i.user_id)=(r.import_id,r.user_id)
                   WHERE r.user_id=%s AND r.preview_id=%s LIMIT 1''', (user_id, preview_id),
            )).fetchone()
            if confirmed and confirmed['selection_sha256'] != selection_hash:
                raise ApiError('experience_preview_already_confirmed', 409)
            known = confirmed or await (await conn.execute(
                '''SELECT id FROM app.interview_experience_imports
                   WHERE user_id=%s AND source_sha256=%s AND selection_sha256=%s''',
                (user_id, value.source_sha256, selection_hash),
            )).fetchone()

            if known:
                import_id = known['id']
            else:
                result = await self._create_experience_banks(conn, user_id, preview, reviewed, value.role)
                saved = await (await conn.execute(
                    '''INSERT INTO app.interview_experience_imports(user_id,preview_id,source_sha256,selection_sha256,result)
                       VALUES(%s,%s,%s,%s,%s) RETURNING id''',
                    (user_id, preview_id, value.source_sha256, selection_hash, Jsonb(result)),
                )).fetchone()
                import_id = saved['id']
                await conn.execute(
                    '''UPDATE app.interview_experience_training_preferences SET revision=revision+1
                       WHERE user_id=%s AND source_sha256=%s''', (user_id, value.source_sha256),
                )
            await conn.execute(
                '''INSERT INTO app.interview_experience_import_requests(user_id,request_id,request_hash,preview_id,import_id)
                   VALUES(%s,%s,%s,%s,%s)''',
                (user_id, key, request_hash, preview_id, import_id),
            )
            return await self._experience_import(conn, user_id, import_id), not known

    async def _create_experience_banks(self, conn, user_id, preview, reviewed, role):
        total = (len(reviewed) + QUESTIONS_PER_BANK - 1) // QUESTIONS_PER_BANK
        await self._require_bank_capacity(conn, user_id, total)
        date = preview['created_at'].date().isoformat()
        base_name = f"面经 · {date} · {preview['source_sha256'][:6]}"
        result = {'role': role, 'banks': [], 'questions': []}
        for index, start in enumerate(range(0, len(reviewed), QUESTIONS_PER_BANK), 1):
            group = reviewed[start:start + QUESTIONS_PER_BANK]
            name = f'{base_name} ({index}/{total})' if total > 1 else base_name
            document = normalized_document(BankDocument(name=name, items=[item for _, item in group]))
            content_hash = digest(document)
            # Internal preview/version keys contain a colon, which is disallowed in external keys.
            internal_key = f'experience:{uuid4()}'
            bank_preview = await self._insert_preview(conn, user_id, internal_key, document, content_hash)
            bank = await self._insert_bank(conn, user_id)
            await self._insert_bank_version(conn, user_id, bank['id'], 1, bank_preview, internal_key, content_hash)
            ref = {'bank_id': str(bank['id']), 'version': 1}
            result['banks'].append({**ref, 'name': name, 'item_count': len(group)})
            result['questions'].extend(
                {**original, 'original_question': original['question'], 'question': item.question,
                 'bank': ref, 'item_id': item.item_id}
                for original, item in group
            )
        return result

    async def _experience_import(self, conn, user_id, import_id):
        row = await (await conn.execute(
            EXPERIENCE_IMPORT_SELECT + ' WHERE i.user_id=%s AND i.id=%s', (user_id, import_id),
        )).fetchone()
        if not row:
            raise ApiError('resource_unavailable', 404)
        return experience_import_view(row)

    async def get_experience_import(self, user, import_id):
        async with self.pool.connection() as conn, conn.transaction():
            await self._auth(conn, user)
            return await self._experience_import(conn, user.user_id, import_id)

    async def list_experience_imports(self, user):
        async with self.pool.connection() as conn, conn.transaction():
            await self._auth(conn, user)
            rows = await (await conn.execute(
                '''SELECT id, result->'banks'->0->>'name' AS name, result->>'role' AS role,
                          jsonb_array_length(result->'questions') AS question_count
                   FROM app.interview_experience_imports WHERE user_id=%s
                   ORDER BY created_at DESC,id DESC''', (user.user_id,),
            )).fetchall()
            return ExperienceImportList(imports=[
                ExperienceImportSummary(import_id=str(row['id']), label=row['name'].split(' (', 1)[0],
                                        role=row['role'], question_count=row['question_count'])
                for row in rows
            ])

    async def experience_selection(self, conn, user_id, receipt, target_text):
        """Select up to two enabled versions from one import, using the actual frozen JD."""
        from .ranking import GENERIC, keywords, score

        available = {}
        for ref in sorted(receipt.banks, key=lambda bank: bank.bank_id):
            try:
                available[ref.bank_id] = await self._version(conn, user_id, ref.bank_id, ref.version, True)
            except ApiError as error:
                if error.code not in ('resource_unavailable', 'question_bank_disabled'):
                    raise
        if not available:
            raise ApiError('experience_no_usable_banks', 409)

        query = keywords(target_text) - GENERIC
        ranked = []
        for order, ref in enumerate(receipt.banks):
            bank = available.get(ref.bank_id)
            if bank:
                marks = [score(item, query, None) for item in bank['document']['items']]
                ranked.append((order, bank, sum(mark > 0 for mark in marks), sum(marks)))
        if len(ranked) > 2:
            ranked.sort(key=lambda item: (-item[2], -item[3], item[0]))
            ranked = sorted(ranked[:2], key=lambda item: item[0])
        banks = [{key: entry[1][key] for key in ('bank_id', 'version', 'revision', 'content_sha256')}
                 for entry in ranked]
        selected_ids = {bank['bank_id'] for bank in banks}
        selected_questions = sum(item.bank.bank_id in selected_ids for item in receipt.questions)
        return {'import_id': receipt.import_id, 'label': receipt.source_label(),
                'source_sha256': receipt.source_sha256, 'total_questions': len(receipt.questions),
                'banks': banks, 'selected_questions': selected_questions}

    async def experience_banks_current(self, conn, user_id, selection):
        expected = {bank['bank_id']: bank['revision'] for bank in selection['banks']}
        rows = await (await conn.execute(
            '''SELECT id,revision,enabled FROM app.question_banks
               WHERE user_id=%s AND id=ANY(%s::uuid[]) ORDER BY id FOR SHARE''',
            (user_id, list(expected)),
        )).fetchall()
        return {str(row['id']): row['revision'] for row in rows if row['enabled']} == expected

    async def commit(self,user,preview_id,key,value):
        preview_id=str(UUID(preview_id));hashed=digest({'preview_id':preview_id,**value.model_dump(mode='json')})
        async with self.pool.connection() as conn,conn.transaction():
            await self._auth(conn,user,True)
            old=await (await conn.execute('SELECT bank_id,version,request_hash FROM app.question_bank_versions WHERE user_id=%s AND request_id=%s',(user.user_id,key))).fetchone()
            if old:
                if old['request_hash']!=hashed:raise ApiError('idempotency_conflict',409)
                return {'bank_id':str(old['bank_id']),'version':old['version']},False
            p=await (await conn.execute('SELECT * FROM app.question_bank_imports WHERE id=%s AND user_id=%s',(preview_id,user.user_id))).fetchone()
            if not p:raise ApiError('resource_unavailable',404)
            used=await (await conn.execute('SELECT 1 FROM app.question_bank_versions WHERE preview_id=%s',(preview_id,))).fetchone()
            if used:raise ApiError('question_bank_preview_already_committed',409)
            if value.bank_id:
                if value.bank_id in defaults():raise ApiError('builtin_question_bank_read_only',403)
                bank=await (await conn.execute('SELECT * FROM app.question_banks WHERE id=%s AND user_id=%s FOR UPDATE',(value.bank_id,user.user_id))).fetchone()
                if not bank:raise ApiError('resource_unavailable',404)
                if bank['current_version']!=value.expected_version:raise ApiError('question_bank_version_conflict',409)
                if bank['current_version']>=30:raise ApiError('question_bank_version_limit',409)
                version=bank['current_version']+1
                await conn.execute('UPDATE app.question_banks SET current_version=%s,revision=revision+1 WHERE id=%s',(version,bank['id']))
            else:
                await self._require_bank_capacity(conn,user.user_id,1)
                bank=await self._insert_bank(conn,user.user_id)
                version=1
            await self._insert_bank_version(conn,user.user_id,bank['id'],version,p,key,hashed)
            return {'bank_id':str(bank['id']),'version':version},True

    async def _version(self,conn,user_id,identity,version,for_training=False):
        identity=str(UUID(str(identity)));builtins=defaults()
        if identity in builtins:
            if version!=1:raise ApiError('resource_unavailable',404)
            return builtins[identity]
        row=await (await conn.execute('''SELECT b.id,b.revision,b.enabled,v.version,v.document,v.content_sha256
            FROM app.question_banks b JOIN app.question_bank_versions v ON v.bank_id=b.id
            WHERE b.id=%s AND b.user_id=%s AND v.version=%s FOR SHARE OF b''',(identity,user_id,version))).fetchone()
        if not row:raise ApiError('resource_unavailable',404)
        if for_training and not row['enabled']:raise ApiError('question_bank_disabled',409)
        return {'bank_id':str(row['id']),'origin':'private',**{k:row[k] for k in ('revision','enabled','version','document','content_sha256')}}

    async def listing(self,user):
        async with self.pool.connection() as conn,conn.transaction():
            await self._auth(conn,user)
            rows=await (await conn.execute('SELECT id,current_version FROM app.question_banks WHERE user_id=%s ORDER BY id',(user.user_id,))).fetchall()
            banks=[summary(b) for b in defaults().values()]
            for row in rows:banks.append(summary(await self._version(conn,user.user_id,row['id'],row['current_version'])))
            return {'banks':banks}

    async def export(self,user,identity,version):
        async with self.pool.connection() as conn,conn.transaction():
            await self._auth(conn,user)
            return await self._version(conn,user.user_id,identity,version)

    async def set_enabled(self,user,identity,value):
        identity=str(UUID(identity))
        async with self.pool.connection() as conn,conn.transaction():
            await self._auth(conn,user,True)
            if identity in defaults():raise ApiError('builtin_question_bank_read_only',403)
            row=await (await conn.execute('SELECT * FROM app.question_banks WHERE id=%s AND user_id=%s FOR UPDATE',(identity,user.user_id))).fetchone()
            if not row:raise ApiError('resource_unavailable',404)
            if row['revision']!=value.expected_revision:raise ApiError('question_bank_revision_conflict',409)
            await conn.execute('UPDATE app.question_banks SET enabled=%s,revision=revision+1 WHERE id=%s',(value.enabled,identity))

    async def resolve(self,conn,user_id,role,refs):
        if not refs:
            bank=next(b for b in defaults().values() if b['role']==role)
            return legacy_pack(role,bank),[summary(bank)]
        banks=[await self._version(conn,user_id,r.bank_id,r.version,True) for r in sorted(refs,key=lambda r:r.bank_id)]
        topics={}
        # Restore the user's explicit order after acquiring shared row locks in stable order.
        banks.sort(key=lambda b:next(i for i,r in enumerate(refs) if r.bank_id==b['bank_id']))
        for bank in banks:
            items=[i for i in bank['document']['items'] if role in i['roles'] and i['kind'] in ('knowledge','short_answer')]
            if not items:raise ApiError('question_bank_role_not_supported',400)
            for item in items:
                tid='b-'+uuid5(NAMESPACE_URL,bank['bank_id']+':'+str(bank['version'])+':'+item['item_id']).hex
                provenance={**summary(bank),'item_id':item['item_id'],'item_sha256':digest(item)}
                topics[tid]={'title':item['title'],'url':item['source_url'],'reference':item['reference'],'base':item['question'],
                             'probe':item['probe'],'retest':item['retest'],'has_reference':bool(item['reference']),'bank_item':provenance}
        fingerprint=digest([{k:b[k] for k in ('bank_id','version','content_sha256')} for b in banks])
        value={'role':role,'version':'bank-selection-v1-'+fingerprint[:16],'review':'declared_not_verified','semantic_scoring_eligible':False,
               'topic_order':list(topics),'topics':topics}
        value['sha256']=digest(value)
        return value,[summary(b) for b in banks]
