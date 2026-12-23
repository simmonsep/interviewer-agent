"""S02A: deterministic context compilation, stable clues, mode isolation, protected fields."""
import asyncio
import json
from uuid import uuid4

import httpx
import pytest

from interview_agent.interviews.agent import ScriptedInterviewer, interview
from interview_agent.interviews.billing import InterviewPolicy
from interview_agent.interviews.context import (
    CONTEXT_VERSION, FULL_SCOPE_BUDGET_BYTES, compact_scope_message,
    compile_interview_context, cross_session, read_answer, this_session)
from interview_agent.runtime.deepseek import BudgetedTransport, DeepSeekProvider
from test_billing import reply
from test_interview_agent import scope


def long_session(mode='interview', turns=8):
    """Six-plus questions where the first topic left the recent window long ago."""
    state = scope(mode, answer='这条回答保持原样：我负责接口与缓存层。')
    first = dict(state['current_question'])
    history = [dict(first, id=str(uuid4()), topic_id='java-concurrency', question_id='java-concurrency-base',
                    text='volatile 计数器的 count++ 在多线程下是否安全？' * 3)]
    # Every later turn uses a different real pack topic, so the first one leaves the window.
    for index in range(1, turns):
        history.append(dict(first, id=str(uuid4()), topic_id='sql-isolation',
                            question_id=f'sql-isolation-base-{index}',
                            text=f'第 {index} 个问题的题干。' * 4))
    state['question_history'] = history
    state['current_question'] = history[-1]
    state['prior_observations'] = [
        {'id': 'obs-early', 'source_session_id': 'session-old', 'answer_id': 'answer-early',
         'answer_quote': '上一场原答节选', 'topic_id': 'java-concurrency', 'label': 'needs_probe',
         'pack_version': 'pack-old', 'summary': '上一场观察：接口幂等仍需核验', 'origin': 'prior_observation_to_retest',
         'assisted': False},
        {'id': 'obs-own', 'source_session_id': state['current_question'].get('session_id', 'this'),
         'answer_id': state['answer']['id'], 'answer_quote': '这条回答保持原样', 'topic_id': 'java-concurrency',
         'label': 'inconclusive', 'pack_version': 'pack-current', 'summary': '本场观察',
         'origin': 'this_session_observation', 'assisted': False},
    ]
    return state


def test_the_same_snapshot_always_compiles_to_the_same_view():
    state = long_session()
    first = compile_interview_context(state)
    second = compile_interview_context(state)
    assert first == second
    assert first['context_version'] == CONTEXT_VERSION
    # No clock, no model: the view carries the frozen deadline unchanged (absent here).
    assert first['working_state']['deadline_at'] is None


def test_frozen_candidate_order_and_jd_anchor_survive_topic_map_reordering():
    state = long_session()
    pack = state['pack']
    checked = {'title': '结构化输出', 'base': 'structured output 兼容方式',
               'generated': {'target_quote': 'structured output'},
               'public_reference': {'quote': 'Only used in the review'}}
    normal = {'title': '结构化输出约束', 'base': 'structured output 校验',
              'generated': {'target_quote': 'structured output'}}
    pack['topics'] = {'normal': normal, 'checked': checked, **pack['topics']}
    pack['topic_order'] = ['checked', 'normal', *pack['topic_order']]
    state['training_context'] = {'jd_text': 'Build agents with structured output.'}

    view = compile_interview_context(state)
    assert view['generated_candidates'] == [
        {'id': 'checked', 'title': '结构化输出', 'has_public_reference': True,
         'reference_target_quote': 'structured output'},
        {'id': 'normal', 'title': '结构化输出约束'},
    ]
    assert [item['id'] for item in view['suggested_topics'][:2]] == ['checked', 'normal']
    assert 'Only used in the review' not in json.dumps(view, ensure_ascii=False)
    assert 'reference_target_quote' not in compile_interview_context(state, budget_bytes=1)['generated_candidates'][0]


def test_an_early_topic_keeps_ids_after_it_leaves_the_recent_window():
    # Coaching mode: the clue comes from another session, which a formal interview must not read.
    state = long_session(mode='coaching', turns=8)
    view = compile_interview_context(state)
    recent = {item['topic_id'] for item in view['question_history']}
    assert 'java-concurrency' not in recent and len(view['question_history']) == 6
    assert 'question_history.latest_6_only' in view['model_view_truncation']
    clue = next(item for item in view['working_state']['unresolved_clues'] if item['observation_id'] == 'obs-early')
    assert clue['topic_id'] == 'java-concurrency' and clue['answer_id'] == 'answer-early'
    assert 'java-concurrency' in view['working_state']['asked_topics']
    assert len(view['working_state']['asked_question_ids']) == 8
    assert view['working_state']['remaining_questions'] == state['policy']['max_questions'] - 8
    # A clue is IDs, never a model-written summary of the old answer.
    assert 'summary' not in clue and 'answer_quote' not in clue


def test_adjacent_topics_wait_until_core_candidates_are_asked():
    """F07Z-193 review: the tail must not drift to adjacent role topics while core remains."""
    s = scope()
    generated = {'title': 'SSE 重连', 'base': 'SSE 断线后怎样保证顺序？', 'probe': '断线窗口怎样补齐？',
                 'retest': '', 'url': '', 'reference': '', 'has_reference': False,
                 'origin': 'jd_generated',
                 'generated': {'kind': 'scenario', 'difficulty': 'foundation',
                               'target_quote': 'streaming protocols (SSE, webhooks)', 'target_kind': 'user_jd'}}
    role = {'title': 'HTTP 幂等', 'base': '客户端重试怎样区分幂等与去重？', 'probe': '同键不同体怎样处理？',
            'retest': '', 'url': '', 'reference': 'HTTP 幂等指重复执行效果相同。'}
    s['pack'] = {'topics': {'g1': generated, 'http-idempotency': role},
                 'topic_order': ['g1', 'http-idempotency'], 'version': 'v'}
    s['jd_coverage'] = [{'id': 'r1', 'quote': 'streaming protocols (SSE, webhooks)', 'section': 'required',
                         'candidates': {'g1': 'jd_generated'},
                         'adjacent': {'http-idempotency': 'role_pack'}}]
    s['question_history'] = []
    s['current_question'] = None
    s['answer'] = None
    view = compile_interview_context(s)
    assert view['adjacent_candidates_allowed'] is False
    assert view['unasked_jd_requirements'][0]['adjacent_topic_ids'] == []
    assert [item['id'] for item in view['suggested_topics']] == ['g1']

    s['question_history'] = [{'id': str(uuid4()), 'topic_id': 'g1', 'question_id': 'g1-base',
                              'kind': 'base', 'text': generated['base']}]
    s['current_question'] = s['question_history'][0]
    view = compile_interview_context(s)
    assert view['adjacent_candidates_allowed'] is True
    assert 'http-idempotency' in [item['id'] for item in view['suggested_topics']]


def test_prompt_requires_adjacent_practice_to_stay_portable_and_followed_up():
    """F07Z-193 review: the 64 KiB tail used product-private source_id/job-goal scenarios."""
    from interview_agent.interviews.agent import system_prompt_for
    s = scope()
    s['jd_coverage'] = [{'id': 'r1', 'quote': 'Build agents', 'candidates': {}, 'adjacent': {}}]
    prompt = system_prompt_for(s)
    assert 'adjacent_candidates_allowed=false' in prompt
    assert '必须至少追问一次' in prompt
    assert '不要使用产品私有字段或跨域场景' in prompt


@pytest.mark.parametrize('mode,cross_visible', [('interview', False), ('coaching', True)])
def test_mode_decides_whether_cross_session_material_is_readable(mode, cross_visible):
    state = long_session(mode=mode)
    view = compile_interview_context(state)
    assert view['mode'] == mode
    if cross_visible:
        assert [item['id'] for item in view['prior_evidence']] == ['obs-early']
        assert 'prior_evidence.mode_isolated' not in view['model_view_truncation']
    else:
        assert view['prior_evidence'] == []
        assert 'prior_evidence.mode_isolated' in view['model_view_truncation']
        assert 'obs-early' not in json.dumps(view, ensure_ascii=False)


def test_this_session_observations_stay_visible_in_a_formal_interview():
    state = long_session(mode='interview')
    view = compile_interview_context(state)
    assert [item['id'] for item in view['prior_observations']] == ['obs-own']
    assert [item['id'] for item in cross_session(state)] == ['obs-early']
    assert [item['id'] for item in this_session(state)] == ['obs-own']


def test_a_tight_budget_drops_loose_material_but_never_the_answer_or_facts():
    state = long_session(mode='coaching')
    state['facts'] = [{'id': str(uuid4()), 'quote': '用户确认的事实。' * 40,
                       'verification': 'user_confirmed_not_external_verified'}]
    full = compile_interview_context(state)
    tight = compile_interview_context(state, budget_bytes=1200)
    assert tight['answer'] == full['answer'] and tight['facts'] == full['facts']
    assert tight['current_question'] == full['current_question']
    assert tight['working_state'] == full['working_state']
    assert tight['early_anchors'] == full['early_anchors']
    assert any(reason.startswith('budget.') for reason in tight['model_view_truncation'])
    assert len(json.dumps(tight, ensure_ascii=False, separators=(',', ':')).encode()) <= 1200 or \
        'budget.exhausted' in tight['model_view_truncation']


def test_an_unknown_origin_row_is_treated_as_current_session_not_as_cross_session():
    state = long_session()
    state['prior_observations'][0].pop('origin')
    assert cross_session(state) == []
    assert [item['id'] for item in this_session(state)] == ['obs-early', 'obs-own']


def model_requests(state, project_root):
    """Run one real graph against a MockTransport and keep every serialised request body."""
    bodies = []
    policy = InterviewPolicy.load(project_root / 'configs/ja05-deepseek-flash.json')

    class Ledger:
        def __init__(self):
            self.policy = policy

        async def reserve(self, *args, **kwargs):
            return str(uuid4())

        async def settle(self, *args, **kwargs):
            return True

    async def prime():
        # The scripted interviewer is deterministic; prime its sequence outside the loop so the
        # sync MockTransport handler never tries to run another event loop.
        scripted = ScriptedInterviewer(state, lambda: asyncio.sleep(0))
        return [await scripted.complete([], []) for _ in range(8)]

    primed = asyncio.run(prime())
    remaining = iter(primed)

    async def scenario():
        def handler(request):
            bodies.append(request.content.decode('utf-8'))
            return httpx.Response(200, json=reply(next(remaining)))

        provider = DeepSeekProvider('offline-not-real',
                                    BudgetedTransport(httpx.MockTransport(handler), Ledger(), None, state))
        try:
            await interview(state, provider, asyncio.Event())
        finally:
            await provider.aclose()

    asyncio.run(scenario())
    return bodies


def test_a_foreign_observation_without_origin_is_excluded_in_a_formal_interview():
    state = long_session()
    state['session_id'] = 'session-current'
    state['prior_observations'][1]['source_session_id'] = 'session-current'
    state['prior_observations'].append({'id': 'obs-foreign',
                                        'source_session_id': 'session-other',
                                        'answer_quote': '外场原答', 'summary': '外场观察',
                                        'topic_id': 'java-concurrency', 'label': 'needs_probe'})
    assert [item['id'] for item in cross_session(state)] == ['obs-early', 'obs-foreign']
    assert [item['id'] for item in this_session(state)] == ['obs-own']
    view = compile_interview_context(state)
    assert 'obs-foreign' not in json.dumps(view, ensure_ascii=False)
    # An old snapshot without session ids keeps its documented behaviour: no false drop.
    old = long_session()
    old['prior_observations'].append({'id': 'obs-untagged', 'answer_quote': '本场旧数据',
                                      'summary': '没有 origin 也没有 source_session_id'})
    assert [item['id'] for item in this_session(old)] == ['obs-own', 'obs-untagged']
    # Coaching may still read cross-session material.
    coached = long_session(mode='coaching')
    coached['session_id'] = 'session-current'
    coached['prior_observations'].append({'id': 'obs-foreign',
                                          'source_session_id': 'session-other'})
    assert 'obs-foreign' in [item['id'] for item in this_session(coached)]


def test_a_middle_turn_stays_reachable_by_question_answer_ids():
    state = long_session(turns=12)
    answers = [{'id': f'answer-{index}', 'question_id': f'question-{index}',
                'topic_id': 'java-concurrency',
                'text': f'第 {index} 题的原答：' + '细节。' * 20, 'assisted': False}
               for index in range(12)]
    state['answers'] = answers
    view = compile_interview_context(state)
    mapping = view['working_state']['question_answer_ids']
    # Question 5 is outside the recent six and the first three anchors.
    assert mapping['question-5'] == 'answer-5'
    # IDs only: no answer text is copied into the map.
    assert '第 5 题的原答' not in json.dumps(mapping, ensure_ascii=False)
    assert read_answer(state, 'answer-5')['text'] == answers[5]['text']
    # Extreme compaction stays safe: the result fits and the map is intact or bounded.
    text = json.dumps(view, ensure_ascii=False)
    compact = compact_scope_message(text, 2000)
    assert compact is not None
    assert len(compact.encode('utf-8')) <= len(text.encode('utf-8')) - 2000
    kept = json.loads(compact)['working_state'].get('question_answer_ids') or {}
    assert 1 <= len(kept) <= 12


def heavy_stage_two():
    """A stage-2 Wiki run: handoff, Wiki candidates and full history metadata."""
    state = long_session(turns=10)
    state['policy'].update(profile='full', max_questions=12,
                           full_simulation={'version': 'full-v1', 'target_low': 10,
                                            'target_high': 12, 'candidate_capacity': 24},
                           coverage={'version': 'project-technical-v1'},
                           adaptive_followup_version='adaptive-followup-v1',
                           bonus_familiarity='bonus-familiarity-v1',
                           feedback_summary={'version': 'project-extractive-v1'},
                           bank_source={'mode': 'bank_plus_role_pack', 'bank_items': 4,
                                        'role_pack_items': 4})
    state['stage'] = {'stage_key': 'tech-2', 'assessment_type': 'technical_depth',
                      'display_name': '二面 · 技术深度与场景迁移', 'stage_goal': '深度与迁移',
                      'history_policy': 'continuous',
                      'policy': {'focus': ['depth', 'transfer'], 'carry_prior': True,
                                 'allow_project': False}}
    for index in range(8):
        identity = f'g-wiki-{index}'
        state['pack']['topics'][identity] = {
            'title': f'Wiki 主题 {index}',
            'base': f'Wiki 复用题面 {index}：状态恢复时如何验证不会重复写入？',
            'probe': f'Wiki 追问 {index}：对账失败时怎样处理？', 'retest': '', 'url': '',
            'reference': '参考原文：' + '恢复与对账细节。' * 20, 'has_reference': True,
            'wiki': {'id': str(uuid4()), 'version': 1, 'topic_key': f'requirement-{index}'},
            'generated': {'kind': 'scenario', 'difficulty': 'intermediate',
                          'target_quote': '状态恢复与回填重放', 'target_kind': 'user_jd'},
            'public_reference': {'id': 'langgraph-checkpoints', 'title': 'Checkpoints',
                                 'url': 'https://example.invalid/checkpoints',
                                 'quote': 'EXACT-EVIDENCE-QUOTE：检查点保存进度与待确认标识。'},
        }
        state['pack']['topic_order'].append(identity)
    for entry in state['question_history']:
        entry.update(bank_item={'name': '题库', 'origin': 'private', 'item_id': 'core-x',
                                'item_sha256': 'a' * 64, 'content_sha256': 'b' * 64},
                     wiki={'id': str(uuid4()), 'version': 2, 'topic_key': 'requirement-x'},
                     generated={'kind': 'scenario', 'difficulty': 'intermediate',
                                'target_quote': '状态恢复与回填重放'},
                     public_reference={'id': 'langgraph-checkpoints', 'quote': 'x' * 120},
                     experience_reference={'id': 'src-1', 'url': 'https://example.invalid/1',
                                           'quote': 'y' * 120, 'title': '面经'},
                     pack_version='ja05-role-pack-v1', project_focus=None)
    state['prior_observations'] = [
        {'id': f'obs-{index}', 'source_session_id': 'session-prior',
         'answer_id': f'answer-{index}',
         'answer_quote': f'原答引文 {index}：' + '对账与去重细节。' * 3,
         'topic_id': 'java-concurrency', 'label': 'needs_probe', 'pack_version': 'pack-old',
         'summary': ('HANDOFF-MARKER：上一阶段留下的高信号缺口。' if index == 5
                     else f'观察 {index}') + '摘要' * 20,
         'origin': 'this_session_observation', 'assisted': False,
         'stage_assessment': {'stage_key': 'tech-1', 'assessment_type': 'technical_basics',
                              'dimension': 'basics_accuracy', 'status': 'covered'},
         'reference': {'id': 'ref-1', 'text': '观察引用' * 20}}
        for index in range(6)]
    state['jd_coverage'] = [
        {'id': f'r{index}', 'quote': f'岗位要求 {index}：状态恢复、回填重放、分区倾斜与幂等。',
         'section': 'required', 'importance': 'core',
         'candidates': {f'g-wiki-{index}': 'wiki', 'java-concurrency': 'role_pack'},
         'adjacent': {'sql-isolation': 'role_pack'}}
        for index in range(4)]
    state['facts'] = [{'id': str(uuid4()), 'quote': '事实引用：用户确认的检查点与对账细节。' * 10,
                       'verification': 'user_confirmed_not_external_verified'} for _ in range(3)]
    state['answer'] = {'id': str(uuid4()),
                       'text': 'EXACT-ANSWER-QUOTE：' + '这是当前回答的完整原文。' * 8,
                       'assisted': False}
    state['current_question'] = dict(state['question_history'][-1])
    state['current_question'].update(
        bank_item={'name': '题库', 'origin': 'private', 'item_id': 'core-x',
                   'item_sha256': 'c' * 64, 'content_sha256': 'd' * 64},
        wiki={'id': str(uuid4()), 'version': 3, 'topic_key': 'requirement-current'},
        public_reference={'id': 'langgraph-checkpoints', 'title': 'Checkpoints',
                          'url': 'https://example.invalid/checkpoints',
                          'quote': 'EXACT-EVIDENCE-QUOTE：当前题面的出处原文。'},
        pack_version='ja05-role-pack-v1', parent_question_id=None, project_focus=None)
    state['strategies'] = [
        {'id': f'strategy-{index}', 'title': f'验证策略 {index}',
         'applies_to': ['project'], 'trigger': ['answer'],
         'dimensions': ['verification'], 'example_question': '你怎样验证恢复不重复？' * 4}
        for index in range(2)]
    state['answers'] = [{'id': str(uuid4()), 'question_id': q['id'], 'topic_id': q['topic_id'],
                         'text': '早期原答 ' + '细节。' * 40, 'assisted': False}
                        for q in state['question_history'][:3]]
    state['target'] = {'kind': 'user_jd',
                       'jd_text': '数据平台 JD：' + 'Kafka、Outbox、Schema、状态恢复。' * 10}
    state['training_context'] = {'jd_text': state['target']['jd_text'], 'direction': '数据平台'}
    return state


def test_stage_two_wiki_request_fits_the_default_payload_limit(project_root):
    state = heavy_stage_two()
    bodies = model_requests(state, project_root)
    sizes = [len(body.encode('utf-8')) for body in bodies]
    assert sizes and max(sizes) <= 32768, sizes
    joined = '\n'.join(bodies)
    assert state['answer']['text'] in joined
    assert 'EXACT-EVIDENCE-QUOTE' in joined
    # The real W2 failure was 34,387 B against 32,768 B: the scope message could not be
    # compacted by the 1,619 B excess. Recover that exact excess without losing the
    # protected evidence or the high-signal handoff entry.
    view = compile_interview_context(state, budget_bytes=FULL_SCOPE_BUDGET_BYTES)
    text = json.dumps(view, ensure_ascii=False)
    excess = 34387 - 32768
    limit = len(text.encode('utf-8')) - excess
    compact = compact_scope_message(text, excess)
    assert compact is not None, (len(text.encode('utf-8')), limit,
                                 view['model_view_truncation'])
    assert len(compact.encode('utf-8')) <= limit
    assert state['answer']['text'] in compact
    assert 'EXACT-EVIDENCE-QUOTE' in compact
    assert 'HANDOFF-MARKER' in compact


@pytest.mark.parametrize('mode,cross_visible', [('interview', False), ('coaching', True)])
def test_the_actual_model_request_follows_the_mode_contract(mode, cross_visible, project_root):
    marker = 'SYNTHETIC-CROSS-SESSION-MARK'
    state = long_session(mode=mode)
    state['prior_observations'][0]['summary'] = marker
    bodies = model_requests(state, project_root)
    assert bodies and all(len(body.encode('utf-8')) <= 32768 for body in bodies)
    assert (marker in ' '.join(bodies)) is cross_visible
    current = next(body for body in bodies if state['answer']['text'] in body)
    assert state['answer']['text'] in current
