"""Node 6/7: stage and handoff evidence changes the deterministic candidate order.

The contrasts keep every other input fixed and change one thing:
1. the same first question with two synthetic answers (one exposes a gap);
2. irrelevant, assisted-only or withdrawn evidence (the route must not change);
3. continuous vs independent (the independent stage ignores prior rows entirely).
"""
from interview_agent.interviews.candidates import ranked_candidates, stage_bias

TOPICS = {key: {'title': key, 'base': f'{key} base', 'probe': f'{key} probe'}
          for key in ('t-a', 't-b', 't-c', 't-d')}


def scope(prior=(), *, policy=None, history='continuous'):
    value = {'pack': {'topics': TOPICS, 'topic_order': list(TOPICS)},
             'question_history': [], 'jd_coverage': [], 'target': {'kind': 'direction'},
             'prior_observations': list(prior)}
    if history:
        value['stage'] = {'process_id': 'p-1', 'stage_id': 's-2', 'history_policy': history,
                          'policy': policy or {'focus': ['basics']}}
    return value


def ids(value):
    return [item['id'] for item in ranked_candidates(value)]


def observation(topic, label, assisted=False):
    return {'topic_id': topic, 'label': label, 'assisted': assisted}


def test_without_evidence_the_order_is_the_pack_order():
    assert ids(scope()) == ['t-a', 't-b', 't-c', 't-d']


def test_an_unresolved_prior_topic_moves_first():
    moved = ids(scope([observation('t-c', 'needs_probe')]))
    assert moved[0] == 't-c'
    assert moved[1:] == ['t-a', 't-b', 't-d']


def test_irrelevant_evidence_does_not_change_the_route():
    assert ids(scope([observation('not-in-pack', 'needs_probe')])) == ids(scope())


def test_assisted_only_evidence_does_not_change_the_route():
    assert ids(scope([observation('t-c', 'needs_probe', assisted=True)])) == ids(scope())


def test_a_mastered_topic_moves_last():
    moved = ids(scope([observation('t-a', 'supported_in_this_answer')]))
    assert moved[-1] == 't-a'


def test_a_depth_stage_keeps_a_mastered_topic_in_play():
    depth = ids(scope([observation('t-a', 'supported_in_this_answer')],
                      policy={'focus': ['depth']}))
    assert depth == ids(scope())


def test_independent_stage_ignores_prior_rows():
    independent = scope([observation('t-c', 'needs_probe')], history='independent')
    assert stage_bias(independent) == {}
    assert ids(independent) == ids(scope())


def test_no_stage_means_no_bias():
    assert stage_bias({'prior_observations': [observation('t-c', 'needs_probe')]}) == {}

def test_a_quick_depth_stage_can_still_open_a_scenario_topic():
    """Under profile=quick there are no generated questions, so the only scenario
    candidates are the authored depth topics; without them every depth round degrades."""
    from interview_agent.interviews.candidates import opening_candidate_ids, scenario_qualified
    from interview_agent.interviews.catalog import depth_pack

    depth = depth_pack()
    pack = {'topics': {**TOPICS, **depth['topics']}, 'topic_order': [*depth['topic_order'], *TOPICS]}
    value = {'pack': pack, 'question_history': [], 'jd_coverage': [], 'target': {'kind': 'user_jd'},
             'policy': {'profile': 'quick'},
             'stage': {'stage_id': 's-1', 'process_id': 'p-1', 'history_policy': 'independent',
                       'assessment_type': 'technical_depth', 'policy': {'focus': ['depth']}}}
    qualified = [identity for identity in pack['topics'] if scenario_qualified(value, identity)]
    assert qualified, 'a quick depth stage must have at least one scenario candidate'
    assert opening_candidate_ids(value)[0] in qualified


def test_a_depth_stage_prefers_a_scenario_candidate_over_a_generic_definition():
    from interview_agent.interviews.candidates import ranked_candidates
    pack = {'topics': {
        'agent-tools': {'title': '通用定义', 'reference': '参考', 'url': '', 'base': '工具参数校验后还要检查什么？'},
        'sql-isolation': {'title': '场景题', 'reference': '参考', 'url': '', 'base': '事务隔离在报表下如何取舍？',
                          'generated': {'kind': 'scenario', 'target_requirement_id': 'r1'}}},
        'topic_order': ['agent-tools', 'sql-isolation']}
    depth = {'pack': pack, 'question_history': [], 'jd_coverage': [],
             'stage': {'assessment_type': 'technical_depth', 'history_policy': 'independent',
                       'policy': {'focus': ['depth']}}}
    assert ranked_candidates(depth)[0]['id'] == 'sql-isolation'
    # Without a qualifying scenario candidate the generic one is still available (bounded).
    bare = {**pack, 'topics': {'agent-tools': pack['topics']['agent-tools']},
            'topic_order': ['agent-tools']}
    assert ranked_candidates({**depth, 'pack': bare})[0]['id'] == 'agent-tools'
    # Another stage is not reordered by this rule.
    basics = {**depth, 'stage': {'assessment_type': 'technical_basics',
                                 'history_policy': 'independent', 'policy': {'focus': []}}}
    assert ranked_candidates(basics)[0]['id'] == 'agent-tools'


def test_an_hr_stage_admits_and_opens_with_hr_topics_only():
    from interview_agent.interviews.candidates import allowed_candidate_ids, opening_candidate_ids
    topics = {**TOPICS, 'hr-motivation': {'title': 'hr'}, 'hr-collaboration': {'title': 'hr'}}
    value = {'pack': {'topics': topics, 'topic_order': list(topics)},
             'question_history': [], 'jd_coverage': [], 'target': {'kind': 'user_jd'},
             'stage': {'stage_id': 's-1', 'process_id': 'p-1', 'history_policy': 'continuous',
                       'assessment_type': 'hr', 'policy': {'focus': []}}}
    allowed = allowed_candidate_ids(value)
    assert allowed and all(item.startswith('hr-') for item in allowed), allowed
    assert opening_candidate_ids(value)[0].startswith('hr-')