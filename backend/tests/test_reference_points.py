"""Reference-point scoring: coverage, restatement penalty and unscorable topics."""
from interview_agent.evaluation.reference_points import REFERENCE_POINTS, score, stage_means


def test_a_point_is_satisfied_only_with_all_required_terms():
    result = score('服务端还要校验资源归属和权限', 'agent-tools')
    assert 'ownership' in result['satisfied'] and 'permission' in result['satisfied']
    assert 'budget' in result['missing'] and 'commit' in result['missing']
    assert result['coverage'] == 0.5 and result['restates'] is False


def test_copying_the_reference_is_penalized():
    reference = '锁值应标识持有者；释放时原子比较标识再删除。过期时间限定锁的有效期。'
    copied = score(reference, 'redis-lock', reference)
    assert copied['coverage'] == 1.0 and copied['restates'] is True
    assert copied['score'] == 0.5
    own = score('锁值用持有者标识，释放时用 Lua 原子比较删除，并设置过期时间和续期。', 'redis-lock', reference)
    assert own['restates'] is False and own['score'] >= 0.9


def test_a_topic_without_a_checklist_is_unscorable():
    assert score('任何回答', 'not-a-topic') is None
    assert set(REFERENCE_POINTS) >= {'agent-tools', 'depth-failure', 'biz-priority'}


def test_stage_means_counts_unscorable_answers_instead_of_guessing():
    record = {'answers': [
        {'stage': 'tech-1', 'answer_text': '资源归属 权限 预算 提交',
         'question': {'topic': 'agent-tools'}, 'observations': [{'evidence_quote': 'x'}]},
        {'stage': 'tech-1', 'answer_text': '随便',
         'question': {'topic': 'not-a-topic'}, 'observations': [{}]}]}
    means = stage_means(record)
    assert means['tech-1'] == 1.0 and means['_unscorable'] == 1
