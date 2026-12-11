"""F07Z-268: the planner must be shown the job even if it spends its tool rounds elsewhere,
and a zero-question plan must say *why* it is zero.
"""
import asyncio
import json

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from interview_agent.interview_prep.planner import PlanningFailed, _extract, plan_from
from interview_agent.interview_prep.planning import (PlanningGuard, _trim, build_planner,
                                                     normalize_plan, opening_message)

JD = '岗位职责\n负责多轮 Agent 的会话恢复；工具执行；离线评测；Python 异步取消。\n任职要求\n熟悉 PostgreSQL 事务隔离。'


class Recorder(BaseChatModel):
    responses: list = []
    index: int = 0
    seen: list = []

    @property
    def _llm_type(self):
        return 'recorder'

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(list(messages))
        response = self.responses[min(self.index, len(self.responses) - 1)]
        self.index += 1
        return ChatResult(generations=[ChatGeneration(message=response)])


def scope(**overrides):
    from interview_agent.interviews.jd_coverage import requirements
    value = {'goal_version': 1, 'role': 'ai-application', 'mode': 'interview', 'max_questions': 12,
             'duration_seconds': 1800, 'target': {'kind': 'job_description', 'title': 'Agent 开发'},
             'draft': None, 'topic_order': ['agent-tools', 'http-idempotency'],
             'resume_item_indexes': [], 'memory': [],
             'question_basis': {'text': JD, 'existing_questions': ['什么是线程？']},
             'jd_coverage': requirements(JD, {})}
    value.update(overrides)
    return value


def test_the_opening_turn_stays_plain_and_the_scope_is_not_duplicated():
    message = opening_message(scope())
    assert isinstance(message, HumanMessage)
    assert message.content == '按当前准备范围给出计划。'


def test_the_answer_only_round_gets_the_job_when_the_planner_never_read_it():
    """F07Z-268: the model spent both tool rounds elsewhere; the last round must not be blind."""
    from interview_agent.interview_prep.billing import MAX_PREPARATION_REQUESTS

    model = Recorder(responses=[
        AIMessage(content='', tool_calls=[{'name': 'list_builtin_interview_topics', 'args': {}, 'id': 'a1'}]),
        AIMessage(content='', tool_calls=[{'name': 'list_builtin_interview_topics', 'args': {}, 'id': 'a2'}]),
        AIMessage(content=json.dumps({'focus_topic_ids': [], 'rationale': 'x'})),
    ])
    agent, guard = build_planner(model, scope(), structured=False,
                                 middleware=PlanningGuard(max_model_calls=MAX_PREPARATION_REQUESTS))
    asyncio.run(agent.ainvoke({'messages': [opening_message(scope())]}, config={'recursion_limit': 12}))

    assert len(model.seen) == MAX_PREPARATION_REQUESTS
    assert guard.scope_injected == 1
    # Only the answer-only round is rescued; the earlier rounds keep their original payload.
    for request in model.seen[:-1]:
        carried = ' '.join(str(getattr(message, 'content', '')) for message in request)
        assert '会话恢复' not in carried
    # The job travels as untrusted *user* data, never as a system instruction.
    rescued = model.seen[-1][-1]
    assert isinstance(rescued, HumanMessage) and '会话恢复' in rescued.content
    # The answer-only round is the last chance: the output contract is restated where the
    # model reads last, so a long injected scope cannot turn the reply into prose.
    assert rescued.content.rstrip().endswith('不要输出解释、前后缀或代码块标记。')
    assert 'generated_questions' in rescued.content and 'focus_topic_ids' in rescued.content
    assert guard.final_round is True


def test_reading_the_scope_normally_injects_nothing():
    from interview_agent.interview_prep.billing import MAX_PREPARATION_REQUESTS

    model = Recorder(responses=[
        AIMessage(content='', tool_calls=[{'name': 'read_preparation_scope', 'args': {}, 'id': 'a1'}]),
        AIMessage(content=json.dumps({'focus_topic_ids': [], 'rationale': 'x'})),
    ])
    agent, guard = build_planner(model, scope(), structured=False,
                                 middleware=PlanningGuard(max_model_calls=MAX_PREPARATION_REQUESTS))
    asyncio.run(agent.ainvoke({'messages': [opening_message(scope())]}, config={'recursion_limit': 12}))
    assert guard.scope_injected == 0
    assert guard.scope_state['delivered'] is True


def test_a_scope_read_then_trimmed_is_sent_again_in_the_answer_round():
    """The private-arm shape: the scope was read, then `_trim` dropped it before the answer."""
    from interview_agent.interview_prep.billing import MAX_PREPARATION_REQUESTS

    long_jd = '岗位职责\n' + '负责多轮 Agent 的会话恢复与工具执行；' * 200
    memory = [{'id': f'obs-{index}', 'topic_id': 'agent-tools', 'label': f'证据{index}',
               'summary': '本机复现记录：' * 150} for index in range(6)]
    frozen = scope(question_basis={'text': long_jd, 'existing_questions': []}, memory=memory)
    model = Recorder(responses=[
        AIMessage(content='', tool_calls=[{'name': 'read_preparation_scope', 'args': {}, 'id': 'a1'}]),
        AIMessage(content='', tool_calls=[{'name': 'read_relevant_memory',
                                           'args': {'topic_id': 'agent-tools'}, 'id': 'a2'}]),
        AIMessage(content=json.dumps({'focus_topic_ids': [], 'rationale': 'x'})),
    ])
    agent, guard = build_planner(model, frozen, structured=False,
                                 middleware=PlanningGuard(max_model_calls=MAX_PREPARATION_REQUESTS))
    asyncio.run(agent.ainvoke({'messages': [opening_message(frozen)]}, config={'recursion_limit': 12}))

    # The tool did run: the decision below is about the payload, not about history.
    assert guard.scope_state['delivered'] is True
    rendered = guard.scope_render()
    second = ' '.join(str(getattr(message, 'content', '')) for message in model.seen[1])
    assert rendered in second
    rescued = model.seen[-1][-1]
    assert isinstance(rescued, HumanMessage) and rendered in rescued.content
    assert guard.scope_injected == 1 and guard.final_round is True


def test_the_injection_decision_looks_at_the_payload_not_at_the_tool_history():
    class FakeRequest:
        def __init__(self, messages):
            self.messages = messages

        def override(self, **kwargs):
            return FakeRequest(kwargs.get('messages', self.messages))

    guard = PlanningGuard(max_model_calls=3, tracer=None)
    guard.final_round = True
    guard.scope_state = {'delivered': True}  # it *was* read earlier
    guard.scope_render = lambda: '{"jd_or_direction": "会话恢复"}'

    present = guard._inject_scope(FakeRequest([HumanMessage(content='范围：{"jd_or_direction": "会话恢复"}')]))
    assert guard.scope_injected == 0 and len(present.messages) == 1

    missing = guard._inject_scope(FakeRequest([HumanMessage(content='只有工具结果')]))
    assert guard.scope_injected == 1 and len(missing.messages) == 2
    assert '会话恢复' in missing.messages[-1].content


def test_trimming_never_drops_the_opening_turn():
    opening = HumanMessage(content='准备范围：' + 'x' * 4000)
    history = [opening]
    for index in range(6):
        history.append(AIMessage(content=f'第 {index} 轮推理' * 60))
        history.append(AIMessage(content=f'第 {index} 轮工具' * 60))
    trimmed = _trim(history, 800)
    assert trimmed[0] is opening
    assert len(trimmed) < len(history)


def test_trimming_keeps_an_oversized_turn_and_the_opening_task():
    """F07Z-269: a 2,500-character JD projects to ~6.2k characters, past the 6k soft budget."""
    opening = HumanMessage(content='按当前准备范围给出计划。')
    view = '{"jd_or_direction": "' + 'x' * 6200 + '"}'
    history = [
        opening,
        AIMessage(content='', tool_calls=[
            {'name': 'read_preparation_scope', 'args': {}, 'id': 'a1'},
            {'name': 'list_builtin_interview_topics', 'args': {}, 'id': 'a2'}]),
        ToolMessage(content=view, tool_call_id='a1'),
        ToolMessage(content='["agent-tools"]', tool_call_id='a2'),
    ]
    # The newest turn is the only turn: dropping it would leave the answer round blind.
    assert _trim(history, 6000) == history


def test_trimming_drops_an_old_turn_whole_and_never_a_tool_result_alone():
    opening = HumanMessage(content='按当前准备范围给出计划。')
    history = [
        opening,
        AIMessage(content='', tool_calls=[{'name': 'read_preparation_scope', 'args': {}, 'id': 'a1'}]),
        ToolMessage(content='x' * 6200, tool_call_id='a1'),
        AIMessage(content='', tool_calls=[{'name': 'read_relevant_memory', 'args': {}, 'id': 'a2'}]),
        ToolMessage(content='[]', tool_call_id='a2'),
    ]
    trimmed = _trim(history, 6000)
    # The oversized scope turn and its call go together; the newest turn and the task stay.
    assert trimmed == [opening, *history[3:]]


@pytest.mark.parametrize(('value', 'expected'), [
    ({}, {'field_present': False, 'accepted': 0}),
    ({'generated_questions': []}, {'field_present': True, 'empty_array': True, 'accepted': 0}),
    ({'generated_questions': 'not a list'}, {'not_a_list': True, 'accepted': 0}),
    ({'generated_questions': [{'title': 't', 'question': 'q', 'target_quote': '不存在的原文'}]},
     {'anchor_not_in_target': 1, 'accepted': 0}),
    ({'generated_questions': [{'title': 't'}]}, {'shape_invalid': 1, 'accepted': 0}),
])
def test_normalize_plan_counts_why_proposals_did_not_survive(value, expected):
    plan = normalize_plan(value, scope())
    diagnostics = plan._generation_diagnostics
    assert diagnostics is not None
    for key, number in expected.items():
        assert diagnostics.get(key) == number, (key, diagnostics)
    assert diagnostics['must_cover'] >= 1


def test_accepted_proposals_record_their_requirement_ids():
    quote = '会话恢复'
    plan = normalize_plan({'generated_questions': [
        {'title': '会话恢复', 'question': '服务重启后如何让同一会话继续等待人工输入？',
         'target_quote': quote, 'target_requirement_id': 'r1'},
    ]}, scope())
    assert len(plan.generated_questions) == 1
    assert plan._generation_diagnostics['accepted'] == 1
    assert plan._generation_diagnostics['requirement_ids'] == ['r1']


def test_a_unique_quote_binds_the_requirement_without_the_model_id():
    """F07Z-277 live runs omitted the optional id; a verbatim quote can bind deterministically."""
    plan = normalize_plan({'generated_questions': [
        {'title': '会话恢复', 'question': '服务重启后如何让同一会话继续等待人工输入？',
         'target_quote': '会话恢复'},
    ]}, scope())
    assert len(plan.generated_questions) == 1
    assert plan.generated_questions[0].target_requirement_id == 'r1'
    assert plan._generation_diagnostics['requirement_inferred'] == 1
    assert plan._generation_diagnostics['requirement_cleared'] == 0
    assert plan._generation_diagnostics['requirement_ids'] == ['r1']


def test_an_ambiguous_quote_stays_unbound():
    """The same phrase in two requirements must not be guessed."""
    from interview_agent.interviews.jd_coverage import requirements
    ambiguous = '负责会话恢复；同时保证会话恢复的可观测性。'
    plan = normalize_plan({'generated_questions': [
        {'title': '会话恢复', 'question': '如何保证会话恢复？', 'target_quote': '会话恢复'},
    ]}, scope(jd_coverage=requirements(ambiguous, {}),
              question_basis={'text': ambiguous, 'existing_questions': []}))
    assert len(plan.generated_questions) == 1
    assert plan.generated_questions[0].target_requirement_id == ''
    assert plan._generation_diagnostics['requirement_inferred'] == 0
    assert plan._generation_diagnostics['requirement_ids'] == []


def test_a_wrong_model_id_is_cleared_rather_than_rebound():
    """A supplied-but-wrong id is a model error: clear it, do not move it to the quote's owner."""
    plan = normalize_plan({'generated_questions': [
        {'title': '会话恢复', 'question': '如何保证会话恢复？',
         'target_quote': '会话恢复', 'target_requirement_id': 'r2'},
    ]}, scope())
    assert len(plan.generated_questions) == 1
    assert plan.generated_questions[0].target_requirement_id == ''
    assert plan._generation_diagnostics['requirement_cleared'] == 1
    assert plan._generation_diagnostics['requirement_inferred'] == 0
    # plan_from normalizes the same plan again; the cleared id must stay empty then too.
    again = normalize_plan(plan, scope())
    assert again.generated_questions[0].target_requirement_id == ''
    assert again._generation_diagnostics['requirement_cleared'] == 1


def test_a_second_normalization_does_not_launder_a_failed_first_pass():
    """`plan_from` normalizes twice; the diagnostic must describe the model's first proposal."""
    first = normalize_plan({}, scope())
    assert first._generation_diagnostics['field_present'] is False
    frozen = {**scope(), 'material_revision': 1, 'selection': None}
    plan = plan_from(first, frozen)
    assert plan['generation_diagnostics']['field_present'] is False
    assert plan['generation_status'] == 'degraded'


def test_plan_from_marks_generated_and_not_needed_plans():
    frozen = {**scope(), 'material_revision': 1, 'selection': None}
    quote = '会话恢复'
    generated = plan_from(normalize_plan({'generated_questions': [
        {'title': '会话恢复', 'question': '如何续接被中断的会话？', 'target_quote': quote},
    ]}, scope()), frozen)
    assert generated['generation_status'] == 'generated'
    assert generated['generated_question_count'] == 1

    no_job = {**frozen, 'question_basis': None}
    plain = plan_from(normalize_plan({'focus_topic_ids': []}, scope()), no_job)
    assert 'generation_status' not in plain and 'generation_diagnostics' not in plain


def test_a_tool_payload_is_never_read_as_the_plan():
    """The scope tool returns JSON; a prose final answer must not turn it into a plan."""
    state = {'messages': [
        HumanMessage(content='按当前准备范围给出计划。'),
        AIMessage(content='', tool_calls=[{'name': 'read_preparation_scope', 'args': {}, 'id': 'a1'}]),
        ToolMessage(content=json.dumps({'jd_or_direction': JD, 'topic_ids': ['agent-tools']}),
                    tool_call_id='a1', name='read_preparation_scope'),
        AIMessage(content='计划完成。'),
    ]}
    with pytest.raises(PlanningFailed) as error:
        _extract(state, PlanningGuard())
    assert error.value.code == 'planning_no_plan'


def test_a_fenced_json_reply_is_still_the_plan():
    state = {'messages': [AIMessage(content='```json\n{"focus_topic_ids": []}\n```')]}
    assert _extract(state, PlanningGuard()) == {'focus_topic_ids': []}


LONG_JD = ('岗位职责\nDesign and implement multi-step agentic workflows, including routing, planning, '
           'tool use, and state management across several services.\n'
           '任职要求\nLeverage agentic coding tools (e.g., Claude Code, Codex) for scaffolding, '
           'refactoring, test generation, and code review in a professional workflow.\n')


def test_an_over_long_verbatim_quote_is_trimmed_instead_of_discarded():
    """F07Z-271: a full English JD line is often 121-233 characters; trimming keeps the anchor."""
    from interview_agent.interviews.jd_coverage import requirements

    line = ('Leverage agentic coding tools (e.g., Claude Code, Codex) for scaffolding, refactoring, '
            'test generation, and code review in a professional workflow.')
    assert len(line) > 120
    plan = normalize_plan({'generated_questions': [
        {'title': '编码工具审查', 'question': '用 agentic 编码工具生成脚手架后，你会按什么顺序审查？',
         'target_quote': line},
    ]}, scope(question_basis={'text': LONG_JD, 'existing_questions': []},
              jd_coverage=requirements(LONG_JD, {})))
    assert len(plan.generated_questions) == 1
    quote = plan.generated_questions[0].target_quote
    assert len(quote) <= 120 and quote in LONG_JD
    assert plan._generation_diagnostics['quote_trimmed'] == 1
    assert plan._generation_diagnostics['accepted'] == 1


def test_an_over_long_quote_that_is_not_in_the_target_is_still_discarded():
    from interview_agent.interviews.jd_coverage import requirements

    invented = 'Not a line from this job description, repeated only to exceed the storage bound ' \
               'and force the planner to reject a fabricated anchor that was never in the text.'
    plan = normalize_plan({'generated_questions': [
        {'title': '编造锚点', 'question': '这道题会引用一个不存在的原文。', 'target_quote': invented},
    ]}, scope(question_basis={'text': LONG_JD, 'existing_questions': []},
              jd_coverage=requirements(LONG_JD, {})))
    assert plan.generated_questions == []
    assert plan._generation_diagnostics['accepted'] == 0
    assert plan._generation_diagnostics.get('quote_trimmed') is None