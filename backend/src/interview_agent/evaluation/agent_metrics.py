"""Deterministic core-Agent metrics over the offline case set (v1.0-2A).

Every judgement delegates to product code - there is no metric-specific rule:

- interview decisions go through ``interviews.contracts.validate_decision`` (and the
  real ``ScriptedInterviewer`` for task success);
- resume rewrites go through ``materials.claim_guard`` (the same guard that gates drafts);
- job research goes through ``career.sources.parse_detail`` (the real endpoint parser);
- the repair vocabulary is ``interviews.agent.REPAIR_GUIDANCE``.

The same case set always produces the same numbers: no clock, no model, no network.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from interview_agent.interviews.agent import REPAIR_GUIDANCE, SAFE_ERROR_CODES, ScriptedInterviewer
from interview_agent.interviews.catalog import pack
from interview_agent.interviews.contracts import validate_decision
from interview_agent.materials import claim_guard

METRICS = ('tool_selection', 'tool_arguments', 'task_success', 'faithfulness')
SCENARIOS = ('interview_opening', 'interview_followup', 'interview_natural_end',
             'material_rewrite', 'job_research')
INTERVIEW_TOOLS = ('read_interview_scope', 'read_topics', 'read_answer', 'submit_interview_action')
RESEARCH_TOOLS = ('read_research_scope', 'search_jobs', 'read_job', 'finish_research', 'ask_user')
MATERIAL_TOOLS = ('read_material_scope', 'read_material', 'write_draft', 'align_materials')
CASE_ID = re.compile(r'^[a-z]{2,3}-[0-9]{2}$')
# Fixed synthetic ids: the Observation contract wants a UUID, and a constant keeps the
# evaluation deterministic.
EVAL_ANSWER_ID = '00000000-0000-4000-8000-0000000000a1'


def load_cases(path):
    rows = []
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def case_ids(cases):
    return [case['case_id'] for case in cases]


def schema_errors(case):
    """The required keys per metric; an empty list means the case is well formed."""
    errors = []
    for key in ('case_id', 'metric', 'scenario'):
        if not case.get(key):
            errors.append(f'missing:{key}')
    if case.get('case_id') and not CASE_ID.fullmatch(str(case['case_id'])):
        errors.append('case_id_shape')
    if case.get('metric') not in METRICS:
        errors.append('metric_unknown')
    if case.get('scenario') not in SCENARIOS:
        errors.append('scenario_unknown')
    required = {'tool_selection': ('available_tools', 'expected_tool', 'calls'),
                'tool_arguments': ('scope', 'first_submission'),
                'task_success': (('expect',) if str(case.get('scenario', '')).startswith('interview')
                                 else ()),
                'faithfulness': ('kind',)}.get(case.get('metric'), ())
    errors.extend(f'missing:{key}' for key in required if key not in case)
    if case.get('metric') == 'faithfulness':
        if case.get('kind') == 'resume' and not {'rewrite', 'source'} <= set(case):
            errors.append('missing:rewrite_or_source')
        if case.get('kind') == 'citation' and not {'scope', 'observation'} <= set(case):
            errors.append('missing:scope_or_observation')
    return errors


def build_scope(*, role='java-backend', answer=None, asked=(), max_questions=4, facts=(),
                bank=False, mode='interview'):
    """A real frozen-scope shape: the product pack plus the session fields the contract reads."""
    role_pack = pack(role)
    topics = dict(role_pack['topics'])
    order = list(role_pack['topic_order'])
    if bank:
        old = topics[order[0]]
        order = ['b-' + 'a' * 16, 'b-' + 'b' * 16]
        topics = {identity: {**old, 'probe': '', 'retest': '',
                             'bank_item': {'item_id': identity}, 'has_reference': True}
                  for identity in order}
        # The answered turn is a bank topic: the replaced pack no longer has the old one.
        asked = (order[0],)
    history = []
    for index, identity in enumerate(asked):
        item = topics[identity]
        history.append({'id': f'asked-{index}', 'topic_id': identity,
                        'question_id': f'{identity}-base', 'kind': 'base',
                        'text': item['base'], 'assisted': False, 'fact_id': None})
    current = history[-1] if history else None
    scope = {'session_id': 'session-eval', 'policy': {'role': role, 'mode': mode,
                                                     'version': 'ja05-policy-v1',
                                                     'max_questions': max_questions},
             'pack': {**role_pack, 'topics': topics, 'topic_order': order},
             'target': {'kind': 'direction', 'direction': '通用'}, 'facts': list(facts),
             'prior_observations': [], 'question_history': history,
             'current_question': current, 'answer': None, 'assisted_topics': []}
    if answer is not None and current is not None:
        # The Observation contract requires a UUID answer id.
        scope['answer'] = {'id': EVAL_ANSWER_ID, 'text': answer,
                           'assisted': False, 'question_id': current['id']}
    return scope


def scope_from(spec):
    return build_scope(**(spec or {}))


def _refusal(error):
    text = str(error)
    return text if text in SAFE_ERROR_CODES else 'invalid_interview_decision_schema'


def tool_selection(cases):
    total = wrong = redundant = calls = correct = 0
    for case in cases:
        total += 1
        available = set(case['available_tools'])
        submitted = list(case['calls'])
        correct += int(bool(submitted) and submitted[0] == case['expected_tool'])
        for index, name in enumerate(submitted):
            calls += 1
            if name not in available:
                wrong += 1
            elif index and name == submitted[index - 1]:
                redundant += 1
    return {'cases': total,
            'accuracy': round(correct / total, 4) if total else None,
            'wrong_tool_rate': round(wrong / calls, 4) if calls else None,
            'redundant_call_rate': round(redundant / calls, 4) if calls else None}


def tool_arguments(cases):
    total = first_pass = repaired = recovered = 0
    breakdown = {}
    for case in cases:
        total += 1
        try:
            validate_decision(scope_from(case['scope']), case['first_submission'])
        except (ValueError, TypeError, KeyError) as error:
            code = _refusal(error)
            breakdown[code] = breakdown.get(code, 0) + 1
        else:
            first_pass += 1
            continue
        if case.get('repaired_submission') is None:
            continue
        repaired += 1
        try:
            validate_decision(scope_from(case['scope']), case['repaired_submission'])
        except (ValueError, TypeError, KeyError) as error:
            code = _refusal(error)
            breakdown[code] = breakdown.get(code, 0) + 1
        else:
            recovered += 1
    post = first_pass + recovered
    return {'cases': total,
            'first_pass_accuracy': round(first_pass / total, 4) if total else None,
            'post_repair_accuracy': round(post / total, 4) if total else None,
            'repair_recovery_rate': round(recovered / repaired, 4) if repaired else None,
            'error_breakdown': dict(sorted(breakdown.items())),
            'repair_hints_known': sorted(code for code in breakdown if code in REPAIR_GUIDANCE)}


def _scripted_decision(scope):
    async def admit():
        return None
    return ScriptedInterviewer(scope, admit).decision


def _task_case(case):
    scenario = case['scenario']
    expect = case.get('expect') or {}
    if scenario in ('interview_opening', 'interview_followup', 'interview_natural_end'):
        scope = scope_from(case.get('scope'))
        decision = _scripted_decision(scope)
        valid = True
        try:
            validate_decision(scope, decision.model_dump())
        except (ValueError, TypeError, KeyError):
            valid = False
        action_ok = decision.action == expect.get('action')
        topic_ok = ('topic_id' not in expect or decision.topic_id == expect['topic_id'])
        return bool(action_ok and topic_ok and valid == bool(expect.get('valid', True)))
    if scenario == 'material_rewrite':
        hits = claim_guard.claims(case['rewrite'], case['source'])
        within = set(case.get('source_ids') or ()) <= set(case.get('scope_source_ids') or ())
        return bool(not hits and within)
    if scenario == 'job_research':
        from interview_agent.career.sources import parse_detail
        try:
            job = parse_detail(case['source_id'], case['job_id'], case['payload'])
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            return expect.get('status') == str(error)
        return expect.get('status') == 'detail_readable' and job.title == expect.get('title', job.title)
    raise ValueError('scenario_unknown')


def task_success(cases):
    by_scenario = {}
    passed_total = 0
    for case in cases:
        row = by_scenario.setdefault(case['scenario'], {'cases': 0, 'passed': 0})
        ok = _task_case(case)
        row['cases'] += 1
        row['passed'] += int(ok)
        passed_total += int(ok)
    for row in by_scenario.values():
        row['rate'] = round(row['passed'] / row['cases'], 4)
    return {'overall': round(passed_total / len(cases), 4) if cases else None,
            'by_scenario': dict(sorted(by_scenario.items()))}


def _citation_grounded(case):
    scope = scope_from(case['scope'])
    current = scope.get('current_question') or {}
    if case.get('ask'):
        target = case['ask']
    else:
        # Ask a topic that is not in this session's history (the current one was asked).
        asked = {question['topic_id'] for question in scope['question_history']}
        next_topic = next((identity for identity in scope['pack']['topic_order']
                           if identity not in asked), current.get('topic_id'))
        target = {'topic_id': next_topic, 'question_id': f'{next_topic}-base'}
    submission = {'action': 'ask_question', 'topic_id': target['topic_id'],
                  'question_id': target['question_id'], 'observation': case['observation']}
    try:
        validate_decision(scope, submission)
    except (ValueError, TypeError, KeyError):
        return False
    return True


def faithfulness(cases):
    resume = [case for case in cases if case.get('kind') == 'resume']
    citation = [case for case in cases if case.get('kind') == 'citation']
    resume_ok = sum(1 for case in resume if not claim_guard.claims(case['rewrite'], case['source']))
    citation_ok = sum(1 for case in citation if _citation_grounded(case))
    total_ok = resume_ok + citation_ok
    return {'cases': len(cases),
            'resume_cases': len(resume),
            'citation_cases': len(citation),
            'resume_grounding_rate': round(resume_ok / len(resume), 4) if resume else None,
            'citation_grounding_rate': round(citation_ok / len(citation), 4) if citation else None,
            'overall_faithfulness': round(total_ok / len(cases), 4) if cases else None}


def evaluate_cases(cases):
    """All four metrics over one case list; deterministic for the same input."""
    grouped = {metric: [case for case in cases if case['metric'] == metric] for metric in METRICS}
    return {'cases': len(cases),
            'tool_selection': tool_selection(grouped['tool_selection']),
            'tool_arguments': tool_arguments(grouped['tool_arguments']),
            'task_success': task_success(grouped['task_success']),
            'faithfulness': faithfulness(grouped['faithfulness'])}
