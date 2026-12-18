"""Which sessions one authorization paid for - per run, never by goal alone.

An authorization is created for one run. Reading every session of its first goal
would mix rounds (a rerun on the same goal) and could even cross accounts when a
goal is reused. This module resolves the sessions from the authorization's own
operation ids (preparations and interview runs) and refuses an ambiguous scope.

Rows are read through a small accessor so the function works with both tuple and
dict row factories (the exporter connects with dict rows, the tests use tuples).
"""


def _value(row, name):
    try:
        return row[name]
    except (KeyError, IndexError, TypeError):
        return row[0]


async def sessions_for_authorization(conn, authorization_id):
    """Ordered session ids paid by ``authorization_id``.

    Raises ValueError when the authorization has no calls or when its operations
    resolve to more than one goal (ambiguous - the caller must select a run).
    """
    operations = [_value(row, 'operation_id') for row in await (await conn.execute(
        'SELECT DISTINCT operation_id FROM app.model_http_calls WHERE authorization_id=%s',
        (authorization_id,))).fetchall()]
    if not operations:
        raise ValueError('authorization_has_no_calls')
    goals = {_value(row, 'goal_id') for row in await (await conn.execute(
        '''SELECT goal_id FROM app.career_interview_preparations WHERE id = ANY(%s::uuid[])
           UNION
           SELECT s.goal_id FROM app.career_interviews s
           JOIN app.career_interview_runs r ON r.session_id = s.id
           WHERE r.id = ANY(%s::uuid[])''', (operations, operations))).fetchall()}
    if len(goals) != 1:
        raise ValueError('authorization_goal_ambiguous')
    goal = goals.pop()
    rows = await (await conn.execute(
        '''SELECT DISTINCT s.id FROM app.career_interviews s
           WHERE s.goal_id = %s AND (
             s.id IN (SELECT session_id FROM app.career_interview_runs
                      WHERE id = ANY(%s::uuid[]))
             OR s.id IN (SELECT session_id FROM app.career_interview_preparations
                         WHERE id = ANY(%s::uuid[])))
           ORDER BY s.id''', (goal, operations, operations))).fetchall()
    return [_value(row, 'id') for row in rows]
