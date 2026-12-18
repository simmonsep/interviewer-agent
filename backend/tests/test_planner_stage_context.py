"""Section 2: the planner view carries the stage context, bounded and source-carrying."""
import json

from interview_agent.interview_prep.planning import HANDOFF_LIMIT, _preparation_view


def scope(**overrides):
    value = {'goal_version': 1, 'role': 'ai-application', 'mode': 'interview',
             'max_questions': 12, 'duration_seconds': 2700, 'target': {'kind': 'user_jd'},
             'draft': None, 'topic_order': ['java-concurrency'], 'resume_item_indexes': []}
    return value | overrides


def test_stage_profile_and_handoff_reach_the_planner_view():
    view = _preparation_view(scope(
        stage={'stage_key': 'tech-2', 'assessment_type': 'technical_depth',
               'display_name': '二面', 'stage_goal': '深度与迁移',
               'policy': {'focus': ['depth']}, 'history_policy': 'continuous'},
        business_profile={'id': 'p-1', 'version': 2, 'summary': '画像摘要',
                          'facts': [{'id': 'f-1', 'scope': 'department', 'statement': '事实'}],
                          'simulated': ['模拟条件']},
        stage_handoff=[{'topic_id': f't-{i}', 'label': 'needs_probe'} for i in range(10)]))
    assert view['stage'] == {'stage_key': 'tech-2', 'assessment_type': 'technical_depth',
                             'display_name': '二面', 'stage_goal': '深度与迁移',
                             'policy': {'focus': ['depth']}, 'history_policy': 'continuous'}
    assert view['business_profile']['facts'][0]['id'] == 'f-1'
    assert view['business_profile']['simulated'] == ['模拟条件']
    assert len(view['stage_handoff']) == HANDOFF_LIMIT
    # The whole view stays a bounded request payload.
    assert len(json.dumps(view, ensure_ascii=False)) < 6000


def test_no_stage_keeps_the_old_view_shape():
    view = _preparation_scope = _preparation_view(scope())
    assert 'stage' not in view and 'business_profile' not in view and 'stage_handoff' not in view
