import asyncio
import json

import httpx
import pytest

from interview_agent.api.__main__ import selector_loop
from interview_agent.billing.ledger import BillingUnavailable
from interview_agent.evaluation.action_judge import assess, freeze_labels, judge_inputs, score_index
from interview_agent.evaluation.action_judge_live import JudgeOutputError, judge_task
from interview_agent.evaluation.action_quality import RUBRICS, build_review, review_markdown
from interview_agent.evaluation.followup_prompt import LocalLedger
from interview_agent.evaluation.reviews import item_hash
from interview_agent.runtime.deepseek import BudgetedTransport


def pack_and_scores():
    review, key = build_review([{
        'group': 'jd-a', 'split': 'development', 'context': {'jd': '工具编排'},
        'evidence': {'arm': 'private-version'},
        'execution': {'action': 'followup', 'text': '如何处理失败的工具调用？',
                      'protocol': 'accepted', 'rejections': [], 'fallbacks': []},
    }])
    a = dict.fromkeys(RUBRICS['followup'], 2)
    b = {**a, 'answer_continuity': 1}
    return review, key, *({'Q01': {'O1': {'dimensions': scores, 'reason': '原评审理由', 'unknown': False}}}
                          for scores in (a, b))


def test_freeze_requires_the_exact_disputed_cells_and_preserves_originals():
    review, key, first, second = pack_and_scores()
    decision = {'id': 'Q01', 'option': 'O1', 'dimension': 'answer_continuity',
                'first': 2, 'second': 1, 'score': 1, 'reason': '题面停留在同一主题'}
    frozen = freeze_labels(review, key, first, second, [decision])
    assert frozen['Q01']['O1']['dimensions']['answer_continuity'] == 1
    assert first['Q01']['O1']['dimensions']['answer_continuity'] == 2
    assert frozen['Q01']['O1']['dimensions']['diagnostic_value'] == 2
    with pytest.raises(ValueError, match='action_judge_adjudication_incomplete'):
        freeze_labels(review, key, first, second, [])
    with pytest.raises(ValueError, match='action_judge_adjudication_mismatch'):
        freeze_labels(review, key, first, second, [{**decision, 'first': 1}])


def test_judge_inputs_are_anonymous_and_refuse_a_shared_group():
    review, key, _, _ = pack_and_scores()
    prepared = judge_inputs(review, key, excluded_groups=['another-company'])
    assert prepared['rubric']['version'] == 'action-quality-v2'
    assert 'private-version' not in repr(prepared) and '原评审理由' not in repr(prepared)
    assert prepared['tasks'][0]['id'] == 'Q01/O1'
    with pytest.raises(ValueError, match='action_judge_group_overlap'):
        judge_inputs(review, key, excluded_groups=['jd-a'])


def test_partial_real_session_context_can_render_without_question_limit():
    review = [{'id': 'Q01', 'context': {'jd': '岗位', 'previous_question': '题？',
                                       'answer': '回答', 'question_count': 1},
               'options': {'O1': {'action': 'switch', 'text': '下一问？'}}}]
    assert '已问 1 题。' in review_markdown(review)


def test_assess_preserves_wrong_ranking_and_unknown():
    inputs = {'tasks': [{'id': name, 'dimensions': ['quality']} for name in ('A', 'B')]}
    reference = {'input_sha256': item_hash(inputs), 'kind': 'test', 'checks': [
        {'id': 'A', 'dimension': 'quality', 'above': 'B'},
        {'id': 'B', 'dimension': 'quality', 'score': 0},
    ]}
    rows = [{'id': 'A', 'dimensions': {'quality': 1}, 'reason': 'a', 'unknown': False},
            {'id': 'B', 'dimensions': {'quality': 2}, 'reason': 'b', 'unknown': False}]
    assert assess(inputs, rows, reference)['fail'] == 2
    rows[1].update(dimensions={'quality': None}, unknown=True)
    assert assess(inputs, rows, reference)['unknown'] == 2
    with pytest.raises(ValueError, match='action_judge_response_incomplete'):
        assess(inputs, rows[:1], reference)
    partial = assess(inputs, rows[:1], reference, allow_partial=True)
    assert partial['pending'] == 2 and partial['unknown'] == 0
    with pytest.raises(ValueError, match='action_judge_reference_changed'):
        assess({**inputs, 'changed': True}, rows, reference)


def test_missing_unknown_is_unambiguous_only_for_all_scores_or_all_null():
    inputs = {'tasks': [{'id': 'Q03/O1', 'dimensions': ['coverage', 'timing']}]}
    response = {'id': 'Q03/O1', 'reason': '可回查题量', 'dimensions': {'coverage': 1, 'timing': 2}}
    assert score_index(inputs, [response])['Q03/O1'] == {'coverage': 1, 'timing': 2}
    response['dimensions'] = {'coverage': None, 'timing': 2}
    with pytest.raises(ValueError, match='action_judge_score_type'):
        score_index(inputs, [response])
    response['dimensions']['timing'] = None
    assert score_index(inputs, [response])['Q03/O1'] == {'coverage': None, 'timing': None}
    with pytest.raises(ValueError, match='action_judge_score_type'):
        score_index(inputs, [{**response, 'unknown': False}])


def test_judge_request_uses_budgeted_transport_and_stops_on_missing_usage():
    async def exercise():
        review, digest_key, _, _ = pack_and_scores()
        inputs = judge_inputs(review, digest_key)
        [task] = inputs['tasks']
        ledger = LocalLedger()
        result = {'id': task['id'], 'dimensions': dict.fromkeys(task['dimensions'], 1),
                  'reason': '具备岗位证据', 'unknown': False}
        seen = []

        def respond(request):
            body = json.loads(request.content)
            assert body['response_format'] == {'type': 'json_object'}
            assert body['messages'][1]['role'] == 'user'
            assert json.loads(body['messages'][1]['content']) == task
            seen.append(body)
            usage = {'usage': {'prompt_tokens': 9, 'completion_tokens': 2}} if len(seen) <= 2 else {}
            output = {**result, 'dimensions': {'wrong_key': 1}} if len(seen) == 2 else result
            return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(output)}}], **usage})

        transport = BudgetedTransport(httpx.MockTransport(respond), ledger, None, {})
        async with httpx.AsyncClient(transport=transport) as client:
            assert await judge_task(client, inputs, task, ledger.policy, 'mock') == result
            with pytest.raises(JudgeOutputError, match='action_judge_dimension_keys') as rejected:
                await judge_task(client, inputs, task, ledger.policy, 'mock')
            assert json.loads(rejected.value.receipt['content'])['dimensions'] == {'wrong_key': 1}
            with pytest.raises(BillingUnavailable, match='model_usage_unknown'):
                await judge_task(client, inputs, task, ledger.policy, 'mock')
        assert len(seen) == ledger.reserved == ledger.settled == 3

    asyncio.run(exercise(), loop_factory=selector_loop)
