"""Node 5 review tooling: the packet is complete and private-safe in shape, the sheet is fixed."""
from interview_agent.evaluation.multistage_review import RUBRIC, SCORES, packet, score_sheet


def session():
    return {'id': 's-1', 'status': 'COMPLETED', 'events': [
        {'seq': 1, 'kind': 'question', 'payload': {'topic_id': 'java-concurrency',
                                                   'question_id': 'java-concurrency-base',
                                                   'text': 'volatile count++ 安全吗？'}},
        {'seq': 2, 'kind': 'answer', 'payload': {'text': '不知道'}},
        {'seq': 3, 'kind': 'question', 'payload': {'topic_id': 'java-concurrency',
                                                   'question_id': 'java-concurrency-probe',
                                                   'text': '两个线程读到同一旧值会怎样？'}}]}


def report():
    return {'jd_coverage': [{'id': 'r1', 'importance': 'core', 'asked_count': 1}],
            'observations': [{'label': 'needs_probe', 'evidence_id': 'e-1',
                              'summary': '未区分可见性与原子性',
                              'answer_quote': '不知道', 'evidence_quote': 'happens-before'}]}


def stage():
    return {'stage_key': 'tech-1', 'assessment_type': 'technical_basics',
            'stage_goal': '岗位基础与个人贡献', 'history_policy': 'continuous'}


def test_packet_names_the_stage_the_questions_and_the_evidence():
    text = packet('C', stage(), session(), report(),
                  {'focus_topic_ids': ['java-concurrency'], 'stage_handoff': [{'topic_id': 'x'}]})
    for needle in ('臂 C', 'tech-1', '岗位基础与个人贡献',
                   'java-concurrency-base', 'volatile count++ 安全吗？',
                   'java-concurrency-probe', 'needs_probe', 'e-1', 'happens-before',
                   'core_asked: 1', 'entries: 1'):
        assert needle in text, needle
    # An answer event is not a question: it must not be listed as one.
    assert 'text：不知道' not in text


def test_score_sheet_is_the_same_rubric_for_every_arm():
    sheet = score_sheet(['A', 'B', 'C', 'D'])
    assert set(sheet['arms']) == {'A', 'B', 'C', 'D'}
    assert sheet['allowed'] == list(SCORES)
    for arm in sheet['arms'].values():
        assert set(arm) == set(RUBRIC)
        assert all(cell['score'] is None and cell['reason'] == '' for cell in arm.values())
