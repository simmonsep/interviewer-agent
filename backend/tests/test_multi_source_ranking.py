"""Unified multi-source ordering: sourced experience before pure generated questions."""
import pytest

from interview_agent.interviews.candidates import (
    opening_candidate_ids, preferred_candidate_ids, ranked_candidates, source_of,
)
from interview_agent.interviews.contracts import Decision, question_payload, validate_decision


def topic(title, base, *, generated=False, source=None, reference=''):
    item = {'title': title, 'base': base, 'probe': '', 'retest': '', 'url': '', 'reference': reference,
            'has_reference': bool(reference)}
    if generated:
        item['generated'] = {'target_quote': 'LangGraph 状态恢复', 'target_kind': 'user_jd'}
    if source == 'saved_experience':
        item['saved_experience'] = {'preview_id': 'p1', 'source_sha256': 'a' * 64,
                                    'start': 0, 'end': 4, 'wording': 'original'}
    if source == 'public_experience':
        item['experience_reference'] = {'id': 'e1', 'quote': '恢复后节点执行从哪开始',
                                        'url': 'https://example.test/post'}
    if source == 'wiki':
        item['wiki'] = {'id': 'w1', 'topic_key': 'langgraph', 'question': base}
    return item


def scope(*, extra=None, history=None, coverage=None):
    topics = {
        'saved': topic('LangGraph 状态恢复原题', '上传面经里的恢复问题', generated=False,
                       source='saved_experience'),
        'public': topic('LangGraph 断点恢复', '公开面经里的断点恢复问题', generated=True,
                        source='public_experience'),
        'gen': topic('LangGraph 概念', '通用的 LangGraph 问题', generated=True),
        'role': topic('工具治理', '角色包的工具问题', reference='工具权限与预算'),
    }
    if extra:
        topics.update(extra)
    row = {'id': 'r1', 'quote': 'LangGraph 状态恢复', 'section': 'required',
           'candidates': {'saved': 'saved_experience', 'public': 'public_experience',
                          'gen': 'jd_generated'}, 'adjacent': {}}
    return {
        'pack': {'version': 'test', 'topics': topics,
                 'topic_order': ['saved', 'public', 'gen', 'role']},
        'policy': {'role': 'ai-application', 'mode': 'interview', 'max_questions': 6,
                   'version': 'test', 'allow_project_questions': False},
        'facts': [], 'answer': None, 'current_question': None,
        'question_history': history or [], 'training_context': {'jd_text': 'LangGraph 状态恢复'},
        'strategies': [], 'assisted_topics': [], 'jd_coverage': coverage if coverage is not None else [row],
        'target': {'kind': 'user_jd'},
    }


def ask(topic_id, **overrides):
    payload = {'action': 'ask_question', 'topic_id': topic_id, 'question_id': topic_id + '-base'}
    payload.update(overrides)
    return Decision.model_validate(payload)


def test_sourced_candidates_rank_before_pure_generated_for_the_same_requirement():
    s = scope()
    ranked = ranked_candidates(s)
    assert [item['id'] for item in ranked] == ['saved', 'public', 'gen']
    assert {item['id']: item['source'] for item in ranked} == {
        'saved': 'saved_experience', 'public': 'public_experience', 'gen': 'jd_generated'}
    assert opening_candidate_ids(s)[:2] == ['saved', 'public']


def test_sourced_bonus_cannot_require_a_fallback_while_core_is_available():
    s = scope(coverage=[
        {'id': 'r1', 'importance': 'optional', 'candidates': {'saved': 'saved_experience'}, 'adjacent': {}},
        {'id': 'r2', 'importance': 'core', 'candidates': {'role': 'role_pack'}, 'adjacent': {}},
    ])
    assert opening_candidate_ids(s)[0] == 'role'
    assert preferred_candidate_ids(s) == []
    validate_decision(s, ask('role'))
    s['question_history'] = [{'topic_id': 'role', 'question_id': 'role-base'}]
    assert opening_candidate_ids(s)[0] == 'saved'
    assert preferred_candidate_ids(s) == []
    s['question_history'] = []
    s['jd_coverage'].pop()
    validate_decision(s, ask('role'))


def test_a_pure_generated_first_question_needs_a_recorded_fallback():
    s = scope()
    with pytest.raises(ValueError, match='private_candidate_preferred'):
        validate_decision(s, ask('gen'))
    validate_decision(s, ask('gen', fallback_reason='两条有出处候选都只讲恢复，当前要考实现细节',
                             fallback_candidate_id='saved'))
    validate_decision(s, ask('saved'))


def test_a_generated_question_is_allowed_when_it_is_the_best_for_another_gap():
    s = scope(coverage=[
        {'id': 'r1', 'quote': 'LangGraph 状态恢复', 'section': 'required',
         'candidates': {'saved': 'saved_experience', 'public': 'public_experience'}, 'adjacent': {}},
        {'id': 'r2', 'quote': '工具参数契约', 'section': 'required',
         'candidates': {'gen': 'jd_generated'}, 'adjacent': {}},
    ])
    # `gen` is not the best for r1, but it is the only candidate for r2, so the server must not
    # reject a different-gap choice just because a sourced candidate exists elsewhere.
    validate_decision(s, ask('gen'))


def test_jd_fallback_cannot_reintroduce_an_unmatched_private_base():
    unrelated = topic('Echo service', 'How do you echo HTTP headers?')
    unrelated['bank_item'] = {'origin': 'private'}
    s = scope(extra={'unrelated': unrelated}, coverage=[
        {'id': 'r1', 'quote': 'Audio echo cancellation', 'candidates': {}, 'adjacent': {}},
    ])
    s['pack']['topics'].pop('gen')
    s['pack']['topic_order'].remove('gen')
    s['pack']['topic_order'].insert(0, 'unrelated')
    assert 'unrelated' not in opening_candidate_ids(s)
    with pytest.raises(ValueError, match='source_question_not_matched_to_jd'):
        validate_decision(s, ask('unrelated'))
    validate_decision(s, ask('role'))


def test_scripted_decision_publishes_the_sourced_candidate_before_the_original():
    from interview_agent.interviews.agent import ScriptedInterviewer

    s = scope()
    decision = ScriptedInterviewer(s, lambda: None).decision
    assert decision.topic_id in ('saved', 'public')
    accepted = validate_decision(s, decision)
    payload = question_payload(s, accepted)
    assert payload['source'] in ('saved_experience', 'public_experience')
    assert payload['has_reference'] is False


def test_wiki_inherits_source_rank_and_the_published_payload_keeps_provenance():
    s = scope(extra={'wiki': topic('LangGraph 恢复口径', 'Wiki 里的恢复题', generated=True,
                                   source='wiki')})
    s['pack']['topic_order'].insert(0, 'wiki')
    s['jd_coverage'][0]['candidates']['wiki'] = 'wiki'
    ranked = {item['id']: item['source'] for item in ranked_candidates(s)}
    assert ranked['wiki'] == 'wiki' and ranked['gen'] == 'jd_generated'
    assert 'wiki' in opening_candidate_ids(s)[:3]

    payload = question_payload(s, ask('public'))
    assert payload['source'] == 'public_experience'
    assert payload['has_reference'] is False
    assert payload['experience_reference']['id'] == 'e1'


def test_published_wiki_retains_its_identity_when_quick_view_also_shows_a_public_citation():
    from interview_agent.interviews.context import compile_interview_context

    stored = topic('LangGraph 断点恢复', '如何恢复已保存的节点状态？', generated=True, source='wiki')
    stored['experience_reference'] = {'id': 'archive'}
    s = scope(extra={'wiki': stored})
    s['pack']['topic_order'].insert(0, 'wiki')
    s['jd_coverage'][0]['candidates']['wiki'] = 'wiki'
    view = compile_interview_context(s)
    candidate = next(row for row in view['generated_candidates'] if row['id'] == 'wiki')
    assert candidate['source'] == 'wiki'
    assert candidate['has_wiki'] and candidate['has_experience_reference']


def test_no_jd_keeps_the_old_private_bank_fallback():
    s = scope()
    s.pop('jd_coverage')
    s.pop('training_context')
    s['pack'] = {'version': 'test',
                 'topics': {'role': topic('工具治理', '角色包的工具问题', reference='工具权限与预算'),
                            'private': {**topic('状态恢复', '私有的状态恢复问题'),
                                        'bank_item': {'origin': 'private'}}},
                 'topic_order': ['private', 'role']}
    assert preferred_candidate_ids(s) == []
    validate_decision(s, ask('role'))
