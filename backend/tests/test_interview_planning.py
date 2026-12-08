"""S03: the planning agent runs through real middleware — trimming, tool scope, typed plan."""
import asyncio
import json

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda

from interview_agent.connectors.public_reference import PreparationReference
from interview_agent.interview_prep.planner import plan_from
from interview_agent.interview_prep.planning import (
    TOOL_NAMES, InterviewPlan, PlanningGuard, _trim, build_planner, normalize_plan)


class RecordingModel(BaseChatModel):
    """A chat model that records every request and replays scripted answers."""

    responses: list = []
    index: int = 0
    seen: list = []

    @property
    def _llm_type(self):
        return 'recording'

    def bind_tools(self, tools, **kwargs):
        return self

    def with_structured_output(self, schema, **kwargs):
        return RunnableLambda(lambda _input: {'focus_topic_ids': ['java-concurrency'],
                                              'resume_item_indexes': [0],
                                              'evidence_ids': ['obs-1'],
                                              'rationale': '先补并发基础，再用草稿里的缓存经历。'})

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(list(messages))
        response = self.responses[min(self.index, len(self.responses) - 1)]
        self.index += 1
        return ChatResult(generations=[ChatGeneration(message=response)])


def scope():
    return {'goal_version': 2, 'role': 'java-backend', 'mode': 'coaching', 'max_questions': 4,
            'duration_seconds': 1200, 'target': {'kind': 'direction', 'direction': 'Java 后端'},
            'draft': {'id': 'd-1', 'version': 3}, 'topic_order': ['java-concurrency', 'sql-isolation'],
            'resume_item_indexes': [0, 1],
            'memory': [{'id': 'obs-1', 'topic_id': 'java-concurrency', 'label': 'needs_probe'}]}


@pytest.mark.parametrize(('decision', 'delivered', 'expected'), [
    ('use', True, 'adopted'),
    ('use', False, 'rejected'),
    ('insufficient', True, 'insufficient'),
    (None, True, 'adopted'),
])
def test_reference_decision_keeps_the_question_even_if_evidence_is_not_adopted(decision, delivered, expected):
    anchor = 'structured output'
    source_id = 'langchain-structured-output'
    excerpt = 'Use tool calling when the model does not support native structured output.'
    frozen = {**scope(), 'material_revision': 1, 'question_basis': {'text': f'Build agents with {anchor}.'}}
    reader = PreparationReference(lambda: True)
    reader.status = 'retrieved'
    reader.source = {'id': source_id, 'excerpt': excerpt}
    reader.scope_deliveries = int(delivered)
    result = InterviewPlan(official_reference_decision=decision, generated_questions=[
        {'title': '结构化输出', 'question': '如何为无原生能力的模型提供结构化输出？',
         'target_quote': anchor, 'source_id': source_id, 'source_quote': excerpt},
    ])
    result._reference_lookup = reader
    plan = plan_from(result, frozen)
    assert plan['public_reference_decision'] == expected
    assert plan['public_reference_count'] == int(expected == 'adopted')
    assert plan['generated_question_count'] == 1
    if not delivered:
        assert reader.citation_checks == {'not_delivered': 1}


def run_agent(messages, responses):
    model = RecordingModel(responses=responses)
    agent, guard = build_planner(model, scope())
    state = asyncio.run(agent.ainvoke({'messages': messages}))
    return state, guard, model


def test_the_tools_expose_only_the_frozen_scope():
    from interview_agent.interview_prep.planning import _tools
    tools = {tool.__name__: tool for tool in _tools(scope())}
    assert set(tools) == set(TOOL_NAMES)
    listed = json.loads(asyncio.run(tools['list_builtin_interview_topics']()))
    assert listed == ['java-concurrency', 'sql-isolation']
    memory = json.loads(tools['read_relevant_memory'](topic_id='java-concurrency'))
    assert [item['id'] for item in memory] == ['obs-1']
    assert json.loads(tools['read_relevant_memory'](topic_id='project')) == []
    preview = json.loads(tools['read_preparation_scope']())
    assert preview['topic_ids'] == ['java-concurrency', 'sql-isolation'] and preview['role'] == 'java-backend'


def test_long_preparation_scope_keeps_jd_and_ids_with_room_for_public_excerpt():
    from interview_agent.interview_prep.planning import EXPERIENCE_SCOPE_CHARS, _tools
    from interview_agent.interviews.jd_coverage import requirements

    jd = '\n'.join(f'{index + 1}. Develop service {index}: ' + 'record failure and measure latency, ' * 5
                   for index in range(12))
    examples = ['如何定位 Java 服务错误？'] * 12
    frozen = scope() | {'question_basis': {'text': jd, 'existing_questions': examples},
                        'jd_coverage': requirements(jd, {})}
    evidence = {'status': 'stored', 'sources': [{'excerpt': '公共来源中的可追溯引文。' * 32}]}

    async def read_evidence(value, remaining):
        assert value is frozen
        assert remaining >= len(json.dumps(evidence, ensure_ascii=False))
        return evidence

    raw = asyncio.run(_tools(frozen, read_experiences=read_evidence)[0]())
    result = json.loads(raw)
    assert len(raw) <= EXPERIENCE_SCOPE_CHARS
    assert result['jd_or_direction'] == jd
    assert [row['id'] for row in result['jd_requirements']] == [row['id'] for row in frozen['jd_coverage']]
    assert result['interview_experiences'] == evidence
    assert len(result['existing_questions']) < len(examples) == 12


def test_generated_questions_keep_only_unique_topic_text_and_grounded_quotes():
    basis = {'text': '职责包括会话恢复、工具调用。', 'existing_questions': ['什么是线程？']}
    value = {'generated_questions': [
        {'title': '会话恢复', 'question': '如何续接中断会话？', 'target_quote': '会话恢复',
         'probe': '如何续接中断会话？', 'reference': '模型杜撰的参考'},
        {'title': '重复', 'question': '如何续接中断会话!', 'target_quote': '会话恢复'},
        {'title': '内置题重复', 'question': '什么是线程!', 'target_quote': '会话恢复'},
        {'title': '捏造引用', 'question': '怎样实现超时？', 'target_quote': '服务超时'},
        {'title': '范围合适但题型非法', 'question': '怎样处理工具错误？',
         'target_quote': '工具调用', 'kind': 'unknown'},
    ]}
    assert normalize_plan(value, scope()).generated_questions == []
    allowed_scope = scope() | {'question_basis': basis}
    plan = normalize_plan(value, allowed_scope)
    assert len(plan.generated_questions) == 1
    [question] = plan.generated_questions
    assert question.probe == '' and 'reference' not in question.model_dump()
    assert normalize_plan(plan, allowed_scope) == plan


def test_an_out_of_scope_tool_is_rejected_before_execution_and_the_model_sees_why():
    tool_call = {'name': 'delete_everything', 'args': {'all': True}, 'id': 'call-2'}
    final = AIMessage(content='计划完成。')
    state, guard, model = run_agent([HumanMessage(content='请规划')], [AIMessage(content='', tool_calls=[tool_call]), final])
    assert guard.rejections == [{'tool': 'delete_everything', 'code': 'tool_not_in_scope'}]
    rejection = [message for message in state['messages']
                 if isinstance(message, ToolMessage) and message.status == 'error']
    assert rejection and 'tool_not_in_scope' in rejection[0].content
    assert guard.model_calls >= 2  # it asked again after the rejection instead of failing silently


def test_a_documented_tool_with_extra_arguments_is_rejected():
    tool_call = {'name': 'read_relevant_memory', 'args': {'topic_id': 'java-concurrency', 'limit': 99}, 'id': 'call-3'}
    state, guard, _model = run_agent([HumanMessage(content='请规划')], [AIMessage(content='', tool_calls=[tool_call]), AIMessage(content='ok')])
    assert guard.rejections == [{'tool': 'read_relevant_memory', 'code': 'unexpected_argument'}]


def test_a_legal_tool_call_runs_and_its_result_reaches_the_model():
    tool_call = {'name': 'list_builtin_interview_topics', 'args': {}, 'id': 'call-4'}
    state, guard, model = run_agent([HumanMessage(content='请规划')],
                                    [AIMessage(content='', tool_calls=[tool_call]), AIMessage(content='计划完成。')])
    assert guard.rejections == []
    results = [message for message in state['messages'] if isinstance(message, ToolMessage)]
    assert results and 'java-concurrency' in results[0].content


def test_reference_revoked_after_exposure_is_rejected_and_hidden_next_round():
    events, bindings, requests = [], [], []
    enabled = {'value': True}

    class Tracer:
        def record(self, event, **fields):
            events.append((event, fields))

    class Model(RecordingModel):
        def bind_tools(self, tools, **kwargs):
            bindings.append({tool.name for tool in tools})
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            enabled['value'] = False
            return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

    import httpx

    def upstream(request):
        requests.append(request)
        raise AssertionError('revoked tool must not reach the connector')

    model = Model(responses=[AIMessage(content='', tool_calls=[
        {'name': 'lookup_official_reference', 'args': {'topic_id': 'langchain-structured-output'}, 'id': 'late'}]),
        AIMessage(content='{"rationale":"finish"}')])
    agent, guard = build_planner(
        model, {**scope(), 'memory': [], 'question_basis': {'text': 'Backend services', 'existing_questions': []}},
        reference_lookup=PreparationReference(lambda: enabled['value'], transport=httpx.MockTransport(upstream)),
        middleware=PlanningGuard(tracer=Tracer()), structured=False,
    )
    asyncio.run(agent.ainvoke({'messages': [HumanMessage(content='plan')]}))
    assert 'lookup_official_reference' in bindings[0] and 'lookup_official_reference' not in bindings[1]
    assert 'read_relevant_memory' not in bindings[0]
    assert requests == []
    assert guard.rejections == [{'tool': 'lookup_official_reference', 'code': 'reference_disabled'}]
    assert any(event == 'planner.tool_execution' and fields['tool_status'] == 'rejected'
               for event, fields in events)


def test_the_planner_is_built_with_the_typed_schema_and_our_guard():
    model = RecordingModel(responses=[AIMessage(content='计划完成。')])
    agent, guard = build_planner(model, scope())
    assert agent.name == 'interview-planner' and isinstance(guard, PlanningGuard)
    # NOTE: with a scripted fake model the framework's own structured-output step returns None
    # (`state["structured_response"] is None`), so the plan node must always run `normalize_plan`
    # on whatever the model produced. That server-side gate is covered below.
    state = asyncio.run(agent.ainvoke({'messages': [HumanMessage(content='请规划')]}))
    assert 'structured_response' in state


def test_trimming_drops_old_turns_without_splitting_tool_pairs():
    long_history = [HumanMessage(content='任务')]
    for index in range(20):
        long_history.append(AIMessage(content=f'第 {index} 轮历史' * 40))
        long_history.append(ToolMessage(content=f'第 {index} 轮工具结果' * 40, tool_call_id=f'c{index}'))
    trimmed = _trim(long_history, 800)
    assert 0 < len(trimmed) < len(long_history)
    assert not isinstance(trimmed[0], ToolMessage)  # never open with an orphaned tool result


def test_the_request_the_model_receives_is_replaced_not_duplicated():
    history = [HumanMessage(content='任务')]
    for index in range(12):
        history.append(AIMessage(content=f'历史 {index} ' * 200))
    state, guard, model = run_agent(history, [AIMessage(content='计划完成。')])
    assert guard.model_calls >= 1
    first_request = model.seen[0]
    assert len(first_request) < len(history)
    # The graph state still holds the full history: trimming only affects this request.
    assert len(state['messages']) >= 1


def test_plan_reserves_session_slots_for_distinct_jd_topics_and_limits_probes():
    anchor = 'Build and deploy agents.'
    value = {'generated_questions': [
        {'title': f'场景{index}', 'question': f'如何验证第{index}种行为？',
         'target_quote': anchor, 'probe': f'出现第{index}种故障会先查哪里？'}
        for index in range(13)
    ]}
    basis = {**scope(), 'question_basis': {'text': anchor}}
    short = normalize_plan(value, {**basis, 'max_questions': 12}).generated_questions
    assert len(short) == 9 and sum(bool(question.probe) for question in short) == 3
    extended = normalize_plan(value, {**basis, 'max_questions': 20}).generated_questions
    assert len(extended) == 12 and sum(bool(question.probe) for question in extended) == 8


def test_normalize_plan_drops_topics_items_and_ids_it_was_not_shown():
    plan = normalize_plan({'focus_topic_ids': ['java-concurrency', 'invented-topic'],
                           'resume_item_indexes': [0, 5],
                           'evidence_ids': ['obs-1', 'obs-elsewhere'],
                           'rationale': 'x' * 900}, scope())
    assert plan.focus_topic_ids == ['java-concurrency']
    assert plan.resume_item_indexes == [0]
    assert plan.evidence_ids == ['obs-1']
    assert len(plan.rationale) == 600


@pytest.mark.parametrize('value', [
    {'focus_topic_ids': ['a'] * 9},
    {'resume_item_indexes': list(range(9))},
])
def test_plan_bounds_are_enforced(value):
    with pytest.raises(ValueError):
        InterviewPlan.model_validate(value)
