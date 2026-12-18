"""E2-A2: the eight second-stage capability-routing fixtures."""
from interview_agent.evaluation.capability_routing import Candidate, explain, rank

CONTEXT = {'allowed_topics': {'sql-isolation', 'redis-lock', 'agent-tools'},
           'stack': ('java',), 'seniority': 'intern', 'used_wiki_ids': {'wiki-used'}}


def candidate(**overrides):
    base = dict(id='c-1', origin='static', topic_id='sql-isolation', depth_tier='scenario',
                text='事务隔离下报表两次查询不一致，你怎样定位并验证？', source_id='src-1',
                diagnostic_goal='', stack=('java',), seniority='intern')
    return Candidate(**{**base, **overrides})


def test_1_a_high_quality_scenario_wiki_beats_a_low_quality_static():
    wiki = candidate(id='w-1', origin='wiki', source_id='wiki-src-1', depth_tier='diagnostic',
                     diagnostic_goal='对账收敛',
                     text='退款已执行但本地未记录，怎样对账并收敛不确定状态？')
    static = candidate(id='s-1', depth_tier='scenario', text='场景：什么是事务隔离？')
    assert [item.id for item in rank([static, wiki], CONTEXT)] == ['w-1', 's-1']


def test_2_a_low_quality_concept_wiki_loses_to_a_high_quality_static():
    wiki = candidate(id='w-2', origin='wiki', depth_tier='scenario', text='事务隔离是什么？')
    static = candidate(id='s-2', depth_tier='diagnostic',
                       text='隔离级别下并发提交，报表不一致的故障边界与验证方式？')
    ranked = rank([wiki, static], CONTEXT)
    assert ranked[0].id == 's-2'
    # The concept Wiki is not admitted as a depth question at all.
    assert explain(wiki, CONTEXT) == 'depth_metadata_unsubstantiated'


def test_3_homogeneous_candidates_break_ties_deterministically():
    first = candidate(id='c-b', source_id='src-b', text='场景一：峰值下的背压验证方案？')
    second = candidate(id='c-a', source_id='src-a', text='场景二：峰值下的背压验证方案？')
    assert [item.id for item in rank([first, second], CONTEXT)] == ['c-a', 'c-b']


def test_4_a_wiki_used_in_the_first_stage_is_not_reused():
    used = candidate(id='w-used', origin='wiki', source_id='wiki-used', used_stage='wiki-used')
    assert explain(used, CONTEXT) == 'wiki_used_in_earlier_stage'
    assert rank([used], CONTEXT) == []


def test_5_same_topic_with_a_different_diagnostic_goal_is_a_variant():
    first = candidate(id='v-1', origin='wiki', source_id='w-src', diagnostic_goal='定位',
                      text='锁过期后旧持有者写入，怎样定位与修复？')
    second = candidate(id='v-2', origin='wiki', source_id='w-src', diagnostic_goal='验证',
                       text='锁过期后旧持有者写入，怎样验证修复有效？')
    ranked = rank([first, second], CONTEXT)
    assert {item.diagnostic_goal for item in ranked} == {'定位', '验证'}


def test_6_a_reworded_or_upgraded_copy_is_the_same_question():
    old = candidate(id='w-old', origin='wiki', source_id='same-src', version=1,
                    diagnostic_goal='定位', text='锁归属与过期：旧持有者会删掉新锁吗？')
    new = candidate(id='w-new', origin='wiki', source_id='same-src', version=2,
                    diagnostic_goal='定位', text='旧持有者删除新锁：归属标识与原子释放怎么做？')
    ranked = rank([old, new], CONTEXT)
    assert len(ranked) == 1 and ranked[0].id == 'w-new'


def test_7_constraint_conflicts_are_intercepted():
    ios = candidate(id='w-ios', origin='wiki', topic_id='agent-tools', stack=('swift',),
                    text='Agent 工具在 iOS 主线程上的卡顿处理与验证？')
    senior = candidate(id='w-senior', origin='wiki', topic_id='agent-tools', seniority='senior',
                       text='Agent 工具链的架构取舍与容量规划？')
    java = candidate(id='w-java', origin='wiki', topic_id='agent-tools', diagnostic_goal='越权校验',
                     text='Agent 工具越权时，服务端校验点与验证方式？')
    assert explain(ios, CONTEXT) == 'constraint_conflict'
    assert explain(senior, CONTEXT) == 'constraint_conflict'
    assert [item.id for item in rank([ios, senior, java], CONTEXT)] == ['w-java']


def test_8_a_claimed_tier_does_not_bypass_admission():
    claimed = candidate(id='w-claim', origin='wiki', depth_tier='diagnostic',
                        text='解释一下 Redis 是什么。')
    assert explain(claimed, CONTEXT) == 'depth_metadata_unsubstantiated'
    real = candidate(id='w-real', origin='wiki', depth_tier='diagnostic',
                     text='缓存与数据库不一致的故障边界，你怎样验证修复？')
    assert explain(real, CONTEXT) == 'admitted'
    assert rank([claimed, real], CONTEXT)[0].id == 'w-real'
