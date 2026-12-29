"""v1.0-4A: goal archiving and the redacted, rebinding personal backup."""
import json
from uuid import uuid4

import pytest

from test_postgres import client_for, pg_settings, query, signup  # noqa: F401  (fixtures)

pytestmark = [pytest.mark.postgres]

# Column names that must never appear anywhere in the export (a secret or a model path).
FORBIDDEN_KEYS = {'password_hash', 'api_key', 'authorization', 'token', 'cookie',
                  'credentials', 'policy_hash', 'model_path'}
BUILTIN_PREFIX = '00000000-0000-4000-8000-'


def goal_for(client, message='准备自建岗位面试'):
    response = client.post('/api/career-goals/', headers={'Idempotency-Key': uuid4().hex},
                           json={'message': message, 'conditions': {'direction': '产品经理'}})
    assert response.status_code == 202, response.text
    return response.json()


def keys_of(value, prefix=''):
    found = set()
    if isinstance(value, dict):
        for key, item in value.items():
            found.add(key)
            found |= keys_of(item, f'{prefix}{key}.')
    elif isinstance(value, list):
        for item in value:
            found |= keys_of(item, prefix)
    return found


def seed_owned_rows(owner, user_id, goal_id, bank_id):
    """One row per backed-up family, written directly so the export has all five groups."""
    query(owner, '''INSERT INTO app.career_material_sources
        (goal_id,material_revision,request_id,request_hash,name,format,body,content_sha256)
        VALUES (%s,0,%s,%s,'resume.txt','text','我负责接口开发。',%s) RETURNING id''',
          (goal_id, 'src-' + uuid4().hex, 'a' * 64, 'b' * 64))
    query(owner, '''INSERT INTO app.interview_public_sources
        (user_id,role,url,title,excerpt,target_quote,topic_key,content_sha256,excerpt_sha256,source_id)
        VALUES (%s,'ai-application','https://mianstack.com/interview/x','面经','原文片段',
        'Kafka 幂等','requirement-x',%s,%s,'mj-x') RETURNING id''',
          (user_id, 'c' * 64, 'd' * 64))
    query(owner, '''INSERT INTO app.interview_wiki_versions
        (user_id,topic_key,version,status,content_sha256,document,source_kind)
        VALUES (%s,'requirement-x',1,'active',%s,%s,'public_source') RETURNING id''',
          (user_id, 'e' * 64, json.dumps({'title': '面经题', 'question': 'Kafka 幂等怎么做？',
                                          'probe': '', 'kind': 'scenario',
                                          'difficulty': 'intermediate'})))
    session = query(owner, '''INSERT INTO app.career_interviews
        (goal_id,goal_version,material_revision,memory_revision,request_id,request_hash,
         input_payload,version,revision,status,question_count,model_requests,deadline_at)
        VALUES (%s,1,0,0,%s,%s,'{}'::jsonb,1,1,'COMPLETED',1,0,clock_timestamp() + interval '1 hour')
        RETURNING id''', (goal_id, 'ses-' + uuid4().hex, 'f' * 64))[0]['id']
    event = query(owner, '''INSERT INTO app.career_interview_events(session_id,seq,kind,payload)
        VALUES (%s,1,'answer','{}'::jsonb) RETURNING id''', (session,))[0]['id']
    query(owner, '''INSERT INTO app.career_interview_observations(goal_id,session_id,answer_id,payload)
        VALUES (%s,%s,%s,%s) RETURNING id''',
          (goal_id, session, event, json.dumps({'label': 'needs_probe', 'summary': '待核验'})))


def test_archive_filters_and_unarchive_keep_the_history(pg_settings):
    with client_for(pg_settings[0]) as client, client_for(pg_settings[0]) as other:
        client.headers['Origin'] = pg_settings[0].origin
        other.headers['Origin'] = pg_settings[0].origin
        me = signup(client)['user']['id']
        stranger = signup(other)['user']['id']
        goal = goal_for(client)
        path = f"/api/career-goals/{goal['id']}"

        assert client.post(path + '/archive').json()['archived_at']
        assert goal['id'] not in client.get('/api/career-goals/').json()['items']
        assert goal['id'] in client.get('/api/career-goals/?include_archived=true').json()['items']
        body = client.get(path).json()
        assert body['archived_at']
        # Idempotent: a second archive keeps the first timestamp and the goal row.
        again = client.post(path + '/archive').json()
        assert again['archived_at'] == body['archived_at']
        # Nothing is deleted: the goal and its steps are still readable.
        assert client.get(path).json()['id'] == goal['id']

        assert client.post(path + '/unarchive').json()['archived_at'] is None
        assert goal['id'] in client.get('/api/career-goals/').json()['items']
        assert client.post(path + '/unarchive').json()['archived_at'] is None

        # Another account can neither read nor change it.
        assert other.get(path).status_code == 404
        assert other.post(path + '/archive').status_code == 404
        assert other.post(path + '/unarchive').status_code == 404
        query(pg_settings[1], 'DELETE FROM auth.users WHERE id IN (%s,%s) RETURNING id',
              (me, stranger))


def test_backup_export_is_redacted_owned_and_not_the_builtin_bank(pg_settings):
    with client_for(pg_settings[0]) as client, client_for(pg_settings[0]) as other:
        client.headers['Origin'] = pg_settings[0].origin
        other.headers['Origin'] = pg_settings[0].origin
        me = signup(client)['user']['id']
        stranger = signup(other)['user']['id']
        goal = goal_for(client)
        from test_question_banks import imported
        bank = imported(client, {'schema_version': 1, 'name': '我的库', 'items': [
            {'item_id': 'x-1', 'roles': ['general'], 'title': '权衡', 'question': '如何权衡？'}]})
        seed_owned_rows(pg_settings[1], me, goal['id'], bank['bank_id'])

        response = client.get('/api/account/backup/export')
        assert response.status_code == 200, response.text
        document = response.json()
        assert document['schema_version'] == 'workbench-backup-v1'
        assert document['exported_at']
        assert document['goals'][0]['id'] == goal['id']
        assert document['materials']['sources']
        assert document['question_banks']['banks']
        assert document['interview_wiki']['versions']
        assert document['interview_reviews']['observations']
        assert set(document['counts']) >= {'goals.goals', 'materials.sources',
                                           'question_banks.banks'}

        text = json.dumps(document, ensure_ascii=False)
        assert stranger not in text and me not in text
        assert not (keys_of(document) & FORBIDDEN_KEYS), keys_of(document) & FORBIDDEN_KEYS
        assert 'sk-' not in text
        bank_ids = [row['id'] for row in document['question_banks']['banks']]
        assert bank_ids and not any(str(item).startswith(BUILTIN_PREFIX) for item in bank_ids)

        assert other.get('/api/account/backup/export').json()['goals'] == []
        query(pg_settings[1], 'DELETE FROM auth.users WHERE id IN (%s,%s) RETURNING id',
              (me, stranger))


def test_import_rebinds_to_the_caller_and_is_idempotent(pg_settings):
    with client_for(pg_settings[0]) as client:
        client.headers['Origin'] = pg_settings[0].origin
        first = signup(client)['user']['id']
        goal = goal_for(client)
        backup = client.get('/api/account/backup/export').json()
        # Forge ownership: the file claims the goal belongs to someone else.
        forged = json.loads(json.dumps(backup))
        forged['goals'][0]['user_id'] = str(uuid4())
        query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (first,))

    with client_for(pg_settings[0]) as fresh:
        fresh.headers['Origin'] = pg_settings[0].origin
        second = signup(fresh)['user']['id']
        imported = fresh.post('/api/account/backup/import', json=forged)
        assert imported.status_code == 200, imported.text
        body = imported.json()
        assert body['schema_version'] == 'workbench-backup-v1'
        assert body['imported'] >= 1
        owner = query(pg_settings[1], 'SELECT user_id FROM app.career_goals WHERE id=%s',
                      (goal['id'],))[0]['user_id']
        assert str(owner) == second

        repeat = fresh.post('/api/account/backup/import', json=forged).json()
        assert repeat['imported'] == 0 and repeat['skipped'] >= body['imported']
        copies = query(pg_settings[1], 'SELECT count(*) AS n FROM app.career_goals WHERE id=%s',
                       (goal['id'],))[0]['n']
        assert copies == 1
        query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (second,))


def test_invalid_payloads_are_rejected(pg_settings):
    with client_for(pg_settings[0]) as client:
        client.headers['Origin'] = pg_settings[0].origin
        user = signup(client)['user']['id']
        assert client.post('/api/account/backup/import',
                           json={'schema_version': 'other', 'exported_at': 'x'}).status_code == 400
        valid = {'schema_version': 'workbench-backup-v1', 'exported_at': '2026-12-29T00:00:00Z'}
        assert client.post('/api/account/backup/import', json=valid).status_code == 200
        unknown = {**valid, 'materials': {'sources': [{'id': 'x', 'api_key': 'secret'}]}}
        assert client.post('/api/account/backup/import', json=unknown).status_code == 400
        assert client.post('/api/account/backup/import',
                           content=b'x' * (10 * 1024 * 1024 + 1)).status_code == 413
        query(pg_settings[1], 'DELETE FROM auth.users WHERE id=%s RETURNING id', (user,))


def test_the_backup_routes_require_a_session(pg_settings):
    with client_for(pg_settings[0]) as anonymous:
        anonymous.headers['Origin'] = pg_settings[0].origin
        assert anonymous.get('/api/account/backup/export').status_code == 401
        assert anonymous.post('/api/account/backup/import',
                              json={'schema_version': 'workbench-backup-v1',
                                    'exported_at': 'x'}).status_code == 401
