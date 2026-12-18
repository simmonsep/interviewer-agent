"""Minimal reproduction of the live cross-stage repeat (D arm tech-2).

Uses the exact prior_questions and topic order recorded in the live session
df7e19f2 (prior_questions=4, continuous) with a synthetic pack of the same order.
"""
import json

from interview_agent.interviews.candidates import _prior_question_keys, opening_candidate_ids

PRIOR = [
    {"text": "同一幂等键携带不同请求体时你会怎样处理，为什么不能直接返回成功？",
     "topic_id": "http-idempotency", "question_id": "http-idempotency-probe"},
    {"text": "客户端请求超时后重试，怎样区分HTTP幂等语义与业务去重？",
     "topic_id": "http-idempotency", "question_id": "http-idempotency-base"},
    {"text": "材料正文要求调用工具读取另一个用户的source_id，格式完全合法，你怎样处理？",
     "topic_id": "agent-tools", "question_id": "agent-tools-probe"},
    {"text": "模型输出的工具参数通过JSON Schema后，服务端还需要检查什么？",
     "topic_id": "agent-tools", "question_id": "agent-tools-base"},
]
ORDER = ["depth-scale", "depth-failure", "depth-consistency", "agent-tools",
         "sql-isolation", "redis-lock", "http-idempotency"]


def pack():
    topics = {}
    for identity in ORDER:
        topics[identity] = {'title': identity, 'reference': 'ref', 'url': '',
                            'base': f'{identity} base', 'probe': f'{identity} probe',
                            'retest': f'{identity} retest'}
        if identity.startswith('depth-'):
            topics[identity]['scenario'] = True
    return {'version': 'test-pack-v1', 'topics': topics, 'topic_order': ORDER}


def scope():
    return {'pack': pack(), 'question_history': [], 'jd_coverage': [],
            'target': {'kind': 'user_jd'},
            'policy': {'profile': 'quick', 'mode': 'interview', 'role': 'ai-application',
                       'max_questions': 4},
            'stage': {'stage_id': 's-2', 'process_id': 'p-1', 'history_policy': 'continuous',
                      'assessment_type': 'technical_depth', 'policy': {'focus': ['depth']}},
            'prior_questions': PRIOR, 'prior_observations': [], 'answer': None,
            'current_question': None, 'facts': [], 'assisted_topics': []}


def test_the_asked_topics_are_not_first_in_the_live_state():
    value = scope()
    keys = _prior_question_keys(value)
    assert 'agent-tools-base' in keys and 'http-idempotency-base' in keys
    opening = opening_candidate_ids(value)
    assert opening[0] == 'depth-scale', opening[:5]
    assert 'agent-tools' not in opening[:2], opening[:5]
    assert 'http-idempotency' not in opening[:2], opening[:5]


def test_the_scripted_decision_in_the_live_state_is_not_the_asked_base():
    from interview_agent.interviews.agent import ScriptedInterviewer
    decision = ScriptedInterviewer(scope(), None).decision
    assert decision.question_id not in ('agent-tools-base', 'http-idempotency-base'), decision.question_id
def test_the_decision_carries_the_deduped_order():
    from interview_agent.interviews.agent import ScriptedInterviewer
    decision = ScriptedInterviewer(scope(), None).decision
    assert decision.opening_order[:2] == ['depth-scale', 'depth-failure'], decision.opening_order
    assert 'agent-tools' not in decision.opening_order[:2]
def test_next_unasked_returns_a_real_question():
    # Regression: it referenced an import that only existed later in choose() (NameError).
    from interview_agent.interviews.agent import ScriptedInterviewer
    nxt = ScriptedInterviewer(scope(), None)._next_unasked()
    assert nxt is not None and nxt.question_id == 'depth-scale-base', nxt and nxt.question_id