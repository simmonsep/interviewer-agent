"""Node 3: selection, hints, fallbacks and shadow suggestions of the style profile."""
import json

import pytest

from interview_agent.interviews.style_profile import (
    FALLBACKS, compact_hints, load_profile, reason_for, select_group, shadow_followup,
    shadow_ranking,
)

PROFILE = {'schema': 'mianstack-style-profile-v1', 'version': 'v-test',
           'groups': {
               'ai-application||intern': {'enabled': True, 'hints': [
                   {'style': 'failure_boundary', 'applies_when': '回答提到实现',
                    'version': 'v-test'},
                   {'style': 'verification', 'applies_when': '有具体指标', 'version': 'v-test'},
                   {'style': 'solution_compare', 'applies_when': '多方案', 'version': 'v-test'},
                   {'style': 'extension_performance', 'applies_when': '规模', 'version': 'v-test'}]},
               'ai-application|first|intern': {'enabled': False}}}


def scope(**overrides):
    value = {'policy': {'max_questions': 4}, 'question_history': [], 'facts': [],
             'jd_coverage': [], 'answer': None, 'style_profile_mode': 'shadow',
             'style_profile': {'mode': 'shadow', 'version': 'v-test', 'group': 'ai-application||intern',
                               'hints': compact_hints(PROFILE['groups']['ai-application||intern']),
                               'fallback': ''}}
    return value | overrides


def test_a_missing_or_forbidden_profile_is_refused(tmp_path):
    assert load_profile(tmp_path / 'absent.json') is None
    bad = tmp_path / 'bad.json'
    bad.write_text(json.dumps({'groups': {}, 'source_text': 'x'}), encoding='utf-8')
    with pytest.raises(ValueError, match='profile_content_rejected'):
        load_profile(bad)
    extra = tmp_path / 'extra.json'
    extra.write_text(json.dumps({'groups': {'g': {'enabled': True, 'hints': [
        {'style': 'basics', 'applies_when': 'x', 'version': 'v', 'answer': 'no'}]}}}),
        encoding='utf-8')
    with pytest.raises(ValueError):
        load_profile(extra)


def test_selection_prefers_the_specific_group_and_reports_a_missing_one():
    key, group = select_group(PROFILE, role='ai-application', round_key='', recruitment='intern')
    assert key == 'ai-application||intern' and group['enabled']
    # A disabled specific group falls back to the broader one.
    key, _group = select_group(PROFILE, role='ai-application', round_key='first', recruitment='intern')
    assert key == 'ai-application||intern'
    assert select_group(None, role='x') == (None, 'profile_missing')
    assert select_group(PROFILE, role='java-backend') == (None, 'profile_missing')


def test_hints_are_compact_and_bounded():
    hints = compact_hints(PROFILE['groups']['ai-application||intern'])
    assert len(hints) == 3
    assert all(set(hint) == {'style', 'applies_when', 'version'} for hint in hints)


@pytest.mark.parametrize('overrides,expected', [
    ({'style_profile_mode': 'off'}, 'disabled'),
    ({'style_profile': {'group': None}}, 'profile_missing'),
    ({'jd_coverage': [{'importance': 'core', 'asked_count': 0}]}, 'core_gap_priority'),
    ({'experience_selection': {'scope': 'only'}}, 'strict_scope'),
    ({'policy': {'max_questions': 1}, 'facts': [{'id': 'f'}]}, 'budget_tight'),
])
def test_the_five_fallbacks_and_the_active_case(overrides, expected):
    value = scope(**overrides)
    group = value['style_profile'].get('group')
    assert reason_for(value['style_profile_mode'], group=group, scope=value) == expected
    assert set(FALLBACKS) >= {expected} if expected != '' else True


def test_with_a_resume_the_suggestion_is_active():
    value = scope(facts=[{'id': 'f-1'}])
    assert reason_for('shadow', group=value['style_profile']['group'], scope=value) == ''
    assert reason_for('shadow', group=value['style_profile']['group'],
                      scope=scope(policy={'max_questions': 8}, facts=[{'id': 'f'}])) == ''


def test_shadow_ranking_annotates_without_reordering():
    value = scope()
    candidates = ['t-1', 't-2', 't-3']
    result = shadow_ranking(value, candidates)
    assert [item['id'] for item in result] == candidates
    assert all(item['style_match'] for item in result)


def test_shadow_followup_uses_the_answer_cue():
    templates = [{'id': 'impl-failure-verify', 'requires_answer_cue': ['实现', '调用链'],
                  'next_styles': ['failure_boundary']}]
    value = scope(answer={'id': 'a-1', 'text': '我用 Lua 脚本实现了原子释放'})
    suggestion = shadow_followup(value, templates)
    assert suggestion and suggestion['template'] == 'impl-failure-verify'
    assert shadow_followup(scope(answer=None), templates) is None
    assert shadow_followup(scope(style_profile_mode='off', answer={'id': 'a', 'text': '实现'}),
                           templates) is None

def test_on_reorders_only_inside_one_priority_group():
    from interview_agent.interviews.style_profile import apply_style_weight
    value = scope(style_profile_mode='on')
    value['pack'] = {'topics': {'agent-tools': {'base': '工具参数校验'},
                                'depth-failure': {'base': '退款接口故障时如何避免重复'},
                                'sql-isolation': {'base': '事务隔离'}}}
    ranked = [{'id': 'agent-tools', 'requirement_id': 'r1', 'tier': 3},
              {'id': 'depth-failure', 'requirement_id': 'r1', 'tier': 3},
              {'id': 'sql-isolation', 'requirement_id': 'r2', 'tier': 3}]
    assert [item['id'] for item in apply_style_weight(value, ranked)] == [
        'depth-failure', 'agent-tools', 'sql-isolation']
    # A lower tier never overtakes a higher one, even with a style match.
    tiers = [{'id': 'agent-tools', 'requirement_id': 'r1', 'tier': 2},
             {'id': 'depth-failure', 'requirement_id': 'r1', 'tier': 3}]
    assert [item['id'] for item in apply_style_weight(value, tiers)] == ['agent-tools', 'depth-failure']
    # off keeps the order exactly.
    assert [item['id'] for item in apply_style_weight(scope(style_profile_mode='off'), ranked)] == [
        'agent-tools', 'depth-failure', 'sql-isolation']


def test_the_context_projects_hints_and_only_on_injects_the_template():
    from interview_agent.interviews.context import compile_interview_context
    from test_interview_agent import scope as full_scope

    value = full_scope(answer='我用 Lua 实现原子释放')
    value['style_profile'] = {'mode': 'on', 'version': 'v-test', 'group': 'ai-application||intern',
                              'hints': [{'style': 'implementation', 'applies_when': 'x', 'version': 'v-test'}],
                              'templates': [{'id': 'impl-failure-verify', 'requires_answer_cue': ['我用']}]}
    view = compile_interview_context(value)
    assert view['style_profile']['hints'][0]['style'] == 'implementation'
    assert view['style_profile']['followup_template'] == 'impl-failure-verify'
    value['style_profile']['mode'] = 'shadow'
    assert 'followup_template' not in compile_interview_context(value)['style_profile']
    del value['style_profile']
    assert 'style_profile' not in compile_interview_context(value)
def test_the_style_pair_hides_identity_and_scores_six_metrics(tmp_path):
    from interview_agent.evaluation.style_paired_review import STYLE_RUBRIC, build_pair
    built = build_pair({'name': 'off-run', 'markdown': '# off\n'},
                       {'name': 'on-run', 'markdown': '# on\n'},
                       seed=11, directory=tmp_path / 'pair')
    sheet_text = built['sheet'].read_text(encoding='utf-8')
    sheet = json.loads(sheet_text)
    assert set(sheet['cases']) == {'Left', 'Right'}
    assert len(STYLE_RUBRIC) == 6
    for case in sheet['cases'].values():
        assert set(case['scores']) == set(STYLE_RUBRIC)
    # The identities are only in the private mapping.
    assert 'off-run' not in sheet_text and 'on-run' not in sheet_text
    mapping = json.loads(built['mapping'].read_text(encoding='utf-8'))
    assert set(mapping['truth'].values()) == {'off-run', 'on-run'}
def test_the_jd_scenario_carries_when_there_is_no_resume():
    from interview_agent.interviews.style_profile import carrier_for
    jd = scope(target={'kind': 'user_jd',
                       'text': '开发 FastAPI 接口，熟悉 PostgreSQL 事务与并发'})
    assert carrier_for(jd) == 'jd_scenario'
    assert reason_for('shadow', group='ai-application||intern', scope=jd) == ''
    with_resume = scope(facts=[{'id': 'f'}])
    assert carrier_for(with_resume) == 'resume'
    empty = scope(target={'kind': 'direction', 'direction': ''})
    assert carrier_for(empty) is None
    assert reason_for('shadow', group='ai-application||intern', scope=empty) == 'no_resume_fallback'