"""Reference-point scoring: does the answer cover the checkable points of its topic?

Each topic has an authored checklist (a point is satisfied when all `all` terms and
at least one `any` term occur in the answer). Coverage is then penalized when the
answer is a near-verbatim copy of the cited reference - covering the points by
copying the reference is exactly what a reviewer marked as no transfer.

The checklists are content, not model output, so a human can audit them. A topic
without a checklist is reported as unscorable instead of being scored by a
fallback.
"""
from interview_agent.evaluation.answer_quality import restates_reference

REFERENCE_POINTS = {
    'agent-tools': [
        {'id': 'ownership', 'all': ['归属']},
        {'id': 'permission', 'all': ['权限']},
        {'id': 'budget', 'all': ['预算']},
        {'id': 'commit', 'any': ['提交', '幂等']},
    ],
    'sql-isolation': [
        {'id': 'snapshot', 'any': ['快照']},
        {'id': 'level', 'any': ['隔离级别', 'Read Committed', '可重复读', 'Repeatable']},
        {'id': 'time_order', 'any': ['时间顺序', '两次', '语句']},
    ],
    'redis-lock': [
        {'id': 'owner', 'all': ['锁值'], 'any': ['持有者', '标识']},
        {'id': 'atomic_release', 'any': ['原子', 'Lua']},
        {'id': 'expiry', 'any': ['过期', '租期']},
    ],
    'http-idempotency': [
        {'id': 'semantics', 'any': ['幂等语义', '预期效果', '预期服务端效果']},
        {'id': 'dedup', 'any': ['去重', '幂等键']},
        {'id': 'transaction', 'any': ['事务']},
    ],
    'depth-scale': [
        {'id': 'timeout', 'any': ['超时']},
        {'id': 'retry', 'any': ['重试', '熔断']},
        {'id': 'degrade', 'any': ['降级', '排队']},
        {'id': 'observe', 'any': ['指标', '监控', '日志']},
    ],
    'depth-failure': [
        {'id': 'identity', 'any': ['请求身份', '幂等键']},
        {'id': 'result_table', 'any': ['结果表', '先查', '对账']},
        {'id': 'uncertain', 'any': ['不确定', '对不上', '超时']},
    ],
    'depth-consistency': [
        {'id': 'transaction', 'any': ['同一事务', '事务']},
        {'id': 'persist_first', 'any': ['先落结果', '先写结果', '结果落库']},
        {'id': 'recover', 'any': ['恢复', '重复提交', '唯一']},
    ],
    'biz-priority': [
        {'id': 'choice', 'any': ['先做']},
        {'id': 'metric', 'any': ['验证', '指标', '拦截率', '误拦截']},
        {'id': 'risk_basis', 'any': ['风险', '越权']},
    ],
    'biz-tradeoff': [
        {'id': 'boundary', 'any': ['上线', '人工确认']},
        {'id': 'rollback', 'any': ['回滚', '稳定']},
        {'id': 'cost', 'any': ['代价', '取舍']},
    ],
    'biz-metric': [
        {'id': 'metric', 'any': ['指标', '拦截率', '时长']},
        {'id': 'guard', 'any': ['投诉', '误拦', '拆解']},
    ],
    'hr-motivation': [
        {'id': 'motivation', 'any': ['动机', '想做', '兴趣']},
        {'id': 'role_fit', 'any': ['匹配', '角色', '期望']},
    ],
    'hr-collaboration': [
        {'id': 'instance', 'any': ['分歧', '协作', '同学', '社团']},
        {'id': 'action', 'any': ['对齐', '依据', '决定']},
    ],
}


def score(answer, topic, reference=''):
    """Reference-point score for one answer, or None when the topic has no checklist."""
    points = REFERENCE_POINTS.get(str(topic or ''))
    if not points:
        return None
    text = answer or ''
    satisfied, missing = [], []
    for point in points:
        covered = all(term in text for term in point.get('all', ())) and (
            not point.get('any') or any(term in text for term in point['any']))
        (satisfied if covered else missing).append(point['id'])
    coverage = len(satisfied) / len(points)
    penalty = 0.5 if restates_reference(answer, reference) else 0.0
    return {'score': round(max(0.0, coverage - penalty), 3), 'coverage': round(coverage, 3),
            'satisfied': satisfied, 'missing': missing, 'restates': bool(penalty)}


def stage_means(record):
    """Mean reference-point score per stage; unscorable topics are counted, not guessed.

    A verbatim repeated answer adds no information (a reviewer penalizes it), so it
    loses a fixed share on top of its own coverage.
    """
    by_stage, unscorable, seen = {}, 0, set()
    for item in record.get('answers') or ():
        observation = (item.get('observations') or [{}])[0]
        result = score(item.get('answer_text'), (item.get('question') or {}).get('topic'),
                       observation.get('evidence_quote'))
        if result is None:
            unscorable += 1
            continue
        text = item.get('answer_text') or ''
        value = max(0.0, result['score'] - (0.15 if text in seen else 0.0))
        seen.add(text)
        by_stage.setdefault(item.get('stage'), []).append(value)
    means = {stage: round(sum(values) / len(values), 3) for stage, values in by_stage.items()}
    if unscorable:
        means['_unscorable'] = unscorable
    return means
