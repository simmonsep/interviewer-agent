"""Repair: attribution from trusted question structure, support only from qualifying evidence."""
from interview_agent.interviews.stage_assessment import (
    DIMENSIONS, annotate, dimension_for, qualifies, status,
)


def stage(assessment_type, key='tech-1'):
    return {'stage': {'stage_key': key, 'assessment_type': assessment_type}}


def question(topic, kind='base', qid=None, parent=None, source=None):
    value = {'topic_id': topic, 'kind': kind, 'question_id': qid or f'{topic}-{kind}'}
    if parent:
        value['parent_question_id'] = parent
    if source:
        value['source'] = source
    return value


def observation(label='supported_in_this_answer', evidence='e-1', assisted=False,
                quote='我的回答'):
    return {'label': label, 'evidence_id': evidence, 'assisted': assisted,
            'answer_quote': quote}


def test_a_parent_event_id_resolves_even_when_it_is_not_a_pack_question_id():
    # contracts.question_payload() writes the published event id as parent_question_id.
    parent = {'id': 'ev-9', 'question_id': 'java-concurrency-base',
              'topic_id': 'java-concurrency', 'kind': 'base'}
    probe = {'topic_id': 'java-concurrency', 'kind': 'probe',
             'question_id': 'java-concurrency-probe', 'parent_question_id': 'ev-9'}
    assert dimension_for('technical_basics', probe, [parent]) == 'basics_accuracy'
    # An unresolved historical relation stays unknown.
    assert dimension_for('technical_basics', {**probe, 'parent_question_id': 'ev-missing'},
                         [parent]) is None


def test_a_technical_question_in_the_business_stage_is_not_business_priority():
    # It may really be published, but it does not count as having examined priority.
    assert dimension_for('business_judgement', question('java-concurrency')) is None
    assert dimension_for('business_judgement', question('biz-priority')) == 'goal_priority'
    assert dimension_for('business_judgement', question('biz-tradeoff')) == 'tradeoff'
    assert dimension_for('business_judgement', question('biz-metric')) == 'verification_metric'


def test_the_business_pack_uses_the_job_text():
    from interview_agent.interviews.catalog import business_clauses, business_pack
    target = {'kind': 'user_jd',
              'requirements': '开发 FastAPI 接口。\n维护 React 前端。\n熟悉 PostgreSQL 事务。'}
    pack = business_pack(target)
    assert pack['version'].endswith('-jd')
    assert '开发 FastAPI 接口' in pack['topics']['biz-priority']['base']
    assert '维护 React 前端' in pack['topics']['biz-tradeoff']['base']
    assert pack['topic_order'] == ['biz-priority', 'biz-tradeoff', 'biz-metric']
    probes = [pack['topics'][key]['probe'] for key in pack['topic_order']]
    assert len(set(probes)) == 3, probes
    assert all('故障' not in probe or '回滚' not in probe for probe in probes[1:])
    # Without job text the generic template stays.
    assert '开发 FastAPI 接口' not in business_pack()['topics']['biz-priority']['base']


def test_business_clauses_keeps_whole_responsibilities_and_drops_requirements():
    from interview_agent.interviews.catalog import business_clauses
    text = ('岗位职责\n负责 Agent 工具链与工作流编排；参与知识库问答。\n'
            '任职要求\n熟悉 Python 与 PostgreSQL。')
    clauses = business_clauses(text)
    assert clauses[0].startswith('负责 Agent 工具链与工作流编排')
    assert all('熟悉 Python' not in clause for clause in clauses)


def test_hr_growth_is_not_an_availability_assessment():
    assert dimension_for('hr', question('hr-growth')) is None
    assert dimension_for('hr', question('hr-availability')) == 'availability_arrangement'
    assert dimension_for('hr', question('hr-motivation')) == 'motivation_fit'
    assert dimension_for('hr', question('hr-collaboration')) == 'collaboration_example'


PACK = {'topics': {
    'java-concurrency': {'generated': {'kind': 'scenario', 'target_requirement_id': 'r1'}},
    'sql-isolation': {'generated': {'kind': 'knowledge', 'target_requirement_id': 'r2'}},
    'redis-lock': {'generated': {'kind': 'scenario'}}}}


def test_depth_transfer_requires_a_generated_scenario_with_a_jd_link():
    assert dimension_for('technical_depth', question('java-concurrency'), pack=PACK) == 'scenario_transfer'
    # A pure definition question is not transfer even when it is JD-linked.
    assert dimension_for('technical_depth', question('sql-isolation'), pack=PACK) is None
    # A scenario without a requirement link has no evidence.
    assert dimension_for('technical_depth', question('redis-lock'), pack=PACK) is None
    # No generated metadata at all: no claim.
    assert dimension_for('technical_depth', question('java-concurrency')) is None


def test_a_generic_probe_inherits_its_parent_dimension():
    parent = question('sql-isolation', 'base')
    probe = question('sql-isolation', 'probe', parent=parent['question_id'])
    assert dimension_for('technical_basics', parent) == 'basics_accuracy'
    # A probe is not a new dimension by itself: it inherits the parent.
    assert dimension_for('technical_basics', probe, [parent]) == 'basics_accuracy'
    orphan = question('sql-isolation', 'probe', parent='missing-parent')
    assert dimension_for('technical_basics', orphan, [parent]) is None


def test_an_off_topic_or_evidence_less_answer_is_not_supported():
    assert qualifies(observation(label='needs_probe'), '我的回答') is False
    assert qualifies(observation(label='inconclusive'), '我的回答') is False
    assert qualifies(observation(evidence=None), '我的回答') is False
    assert qualifies(observation(quote='没说过的话'), '我的回答') is False
    assert qualifies(observation(assisted=True), '我的回答') is False
    assert qualifies(observation(), '我的回答') is True


def test_a_dimension_is_counted_once_though_each_answer_qualifies():
    asked = question('java-concurrency')
    first, second = observation(), observation()
    chosen = annotate(stage('technical_basics'), first, asked, set(), [asked], '我的回答')
    again = annotate(stage('technical_basics'), second, asked, {chosen}, [asked], '我的回答')
    assert chosen == again == 'basics_accuracy'
    # Each qualifying observation keeps its own eligibility; the stage summary dedupes.
    assert first['stage_assessment']['status'] == 'covered'
    assert second['stage_assessment']['status'] == 'covered'
    assert len({first['stage_assessment']['dimension'], second['stage_assessment']['dimension']}) == 1


def test_a_cited_but_off_topic_answer_stays_pending():
    asked = question('java-concurrency')
    payload = observation(label='needs_probe', quote='不知道')
    annotate(stage('technical_basics'), payload, asked, set(), [asked], '不知道')
    assert payload['stage_assessment']['status'] == 'pending_verification'


def test_status_separates_asked_supported_and_not_asked():
    result = status('hr', asked={'motivation_fit'}, supported={'motivation_fit'})
    assert result['motivation_fit'] == 'supported'
    assert result['collaboration_example'] == 'not_asked'
    result = status('hr', asked={'motivation_fit'})
    assert result['motivation_fit'] == 'asked_not_supported'
    assert status('not-a-stage') == {}


def test_a_question_outside_the_stage_maps_to_nothing():
    assert dimension_for('hr', question('java-concurrency')) is None
    assert dimension_for('technical_depth', question('hr-motivation')) is None
    payload = observation()
    assert annotate(stage('hr', 'hr'), payload, question('java-concurrency')) is None
    assert 'stage_assessment' not in payload
