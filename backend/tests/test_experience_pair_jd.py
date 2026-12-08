import asyncio
from hashlib import sha256
import json
from pathlib import Path
import runpy
import sys

import pytest

from interview_agent.interview_prep.planner import plan_from
from interview_agent.interview_prep.planning import normalize_plan


@pytest.fixture(scope='module')
def controller():
    script = Path(__file__).resolve().parents[2] / 'scripts/check-experience-pairs.py'
    return runpy.run_path(str(script))


@pytest.mark.parametrize(('question', 'intent', 'anchor'), [
    ('某客户报告其 RAG 助手“经常编造事实”。如何区分召回缺失和生成阶段忽略证据？',
     'retrieval_diagnosis', '把人工选中的证据替换进去重放'),
    ('搜索接入 RAG 后出现答非所问，你会怎样验证问题来自检索召回而不是生成阶段？',
     'retrieval_diagnosis', '把人工选中的证据替换进去重放'),
    ('LangGraph 使用 checkpointer 时，外部工具已经写入但进程退出，怎样恢复？',
     'checkpoint_recovery', '业务幂等键'),
    ('研究型 Agent 如何多轮检索，改写 query，并控制延迟？',
     'retrieval_flow', '只有证据不足时才改写查询'),
    ('RAG 应用如何做上下文压缩，减少历史消息占用？',
     'context_compression', '旧历史按主题摘要'),
    ('如何引导客户在团队里推广一个内部研发工具？',
     'unmatched', '暂时没有把握'),
])
def test_short_real_jd_synthetic_candidate_uses_question_intent(controller, question, intent, anchor):
    actual_intent, answer = controller['verified_short_answer'](question)
    assert actual_intent == intent
    assert anchor in answer


@pytest.mark.parametrize('key', ['wiki_question', 'wiki_questions'])
def test_wiki_pair_control_removes_frozen_questions_and_their_coverage(controller, key):
    cached = [{'question': 'Q1', 'probe': 'P1'}, {'question': 'Q2', 'probe': ''}]
    wiki = cached[:1] if key == 'wiki_question' else cached
    basis = {'existing_questions': ['base'] + [item['question'] for item in wiki],
             'known_questions': ['base'] + [item[field] for item in wiki for field in ('question', 'probe')]}
    snapshot = {key: wiki[0] if key == 'wiki_question' else wiki, 'question_basis': basis,
                'jd_coverage': [{'candidates': {'from-wiki': 'wiki', 'ordinary': 'role_pack'}}]}
    if key == 'wiki_questions':
        snapshot['published_wiki_reference_topics'] = ['langgraph-interrupts', 'langchain-streaming']
    assert controller['without_wiki'](snapshot) == {
        'question_basis': {'existing_questions': ['base'], 'known_questions': ['base']},
        'jd_coverage': [{'candidates': {'ordinary': 'role_pack'}}],
    }


def snapshot(tmp_path, text, scope):
    root = tmp_path / '.private'
    folder = root / 'job'
    folder.mkdir(parents=True)
    raw = text.encode('utf-8')
    (folder / 'posting-text.txt').write_bytes(raw)
    meta = {
        'employer': 'Example', 'title': 'Engineer', 'job_id': 42,
        'posting_url': 'https://careers.example.com/42', 'retrieved_date': '2026-11-26',
        'plain_text_sha256': sha256(raw).hexdigest(),
    }
    (folder / 'source-meta.json').write_text(json.dumps(meta), encoding='utf-8')
    (folder / 'evaluation-scope.json').write_text(json.dumps(scope), encoding='utf-8')
    return root, folder


def test_employer_section_is_sliced_from_frozen_source_without_rewriting(controller, tmp_path):
    section = 'Build LangGraph workflows using checkpointing.\nMaintain typed state.'
    text = f'Job posting\n{section}\nOther requirements'
    start = text.index(section)
    root, folder = snapshot(tmp_path, text, {'kind': 'section', 'start': start, 'end': start + len(section)})
    effective, receipt = controller['load_verified_jd'](folder, root)
    assert effective == section
    assert receipt['effective_sha256'] == sha256(section.encode('utf-8')).hexdigest()
    assert receipt['scope_kind'] == 'section'
    assert receipt['reference_topic'] == 'langgraph-checkpoints'

    (folder / 'posting-text.txt').write_text(text + ' extra require­ment', encoding='utf-8')
    with pytest.raises(ValueError, match='verified_jd_source_hash_mismatch'):
        controller['load_verified_jd'](folder, root)


def test_verified_jd_refuses_silent_truncation(controller, tmp_path):
    text = 'LangGraph checkpointing. ' + 'Long role content. ' * 180 + 'More responsibilities.'
    root, folder = snapshot(tmp_path, text, {'kind': 'whole', 'start': 0, 'end': len(text)})
    with pytest.raises(ValueError, match='verified_jd_input_would_be_trimmed'):
        controller['load_verified_jd'](folder, root)


def test_coverage_replay_locks_the_question_set_to_the_verified_jd(controller, tmp_path):
    text = 'Implement transaction guarantees for customer requests.'
    root, folder = snapshot(tmp_path, text, {'kind': 'whole', 'start': 0, 'end': len(text)})
    _effective, jd = controller['load_verified_jd'](folder, root, require_official_topic=False)
    path = root / 'coverage.json'
    receipt = {'version': 'coverage-replay-v1', 'jd_sha256': jd['effective_sha256'],
               'baseline_rows': [{'id': 'r1', 'quote': text, 'candidates': {}}],
               'questions': [{'title': '事务', 'question': '怎样应对提交成功但响应丢失？',
                              'target_quote': 'transaction guarantees'}]}

    def save():
        path.write_text(json.dumps({**receipt, 'sha256': controller['digest'](receipt)}), encoding='utf-8')

    save()
    load = controller['load_coverage_receipt']
    assert load(path, root, jd['effective_sha256'])['questions'] == receipt['questions']
    with pytest.raises(ValueError, match='coverage_receipt_mismatch'):
        load(path, root, 'f' * 64)
    receipt['questions'][0]['public_reference'] = {'id': 'unexpected'}
    save()
    with pytest.raises(ValueError, match='coverage_requires_shared_source_free_questions'):
        load(path, root, jd['effective_sha256'])


def test_live_official_comparison_rejects_synthetic_fixture(controller, monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['check-experience-pairs', '--official-references', '--mode', 'live',
                                     '--execute-live', '--out', '.private/not-used'])
    with pytest.raises(SystemExit) as error:
        controller['main']()
    assert error.value.code == 2
    assert 'live_official_reference_comparison_requires_verified_jd' in capsys.readouterr().err


def test_wide_request_budget_is_opt_in_for_fixed_pack_or_context_validation(controller, monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['check-experience-pairs', '--official-references',
                                     '--interview-payload-kib', '64', '--out', '.private/not-used'])
    with pytest.raises(SystemExit) as error:
        controller['main']()
    assert error.value.code == 2
    assert 'wide_payload_requires_fixed_pack_or_context_validation' in capsys.readouterr().err


def test_fixed_pack_keeps_saved_probes_after_both_normalization_passes(controller):
    jd = 'Maintain transaction guarantees.'
    questions = [{'title': f'Transaction {index}', 'question': f'Explain case {index}.',
                  'probe': f'How would you test case {index}?', 'target_quote': jd}
                 for index in range(10)]
    frozen = {'role': 'java-backend', 'mode': 'interview', 'max_questions': 20, 'duration_seconds': 3600,
              'target': {'kind': 'user_jd'}, 'draft': None, 'resume_item_indexes': [],
              'goal_version': 1, 'material_revision': 0,
              'question_basis': {'text': jd, 'existing_questions': []}}
    replay = controller['CoverageReplayRepository'](None, {
        'jd_sha256': sha256(jd.encode()).hexdigest(), 'questions': questions,
    })

    fresh = normalize_plan({'generated_questions': questions}, frozen)
    reloaded = plan_from(asyncio.run(replay.plan(frozen)), frozen)['generated_questions']
    assert sum(bool(item.probe) for item in fresh.generated_questions) == 8
    assert [item['probe'] for item in reloaded] == [item['probe'] for item in questions]
    assert [item['question'] for item in reloaded] == [item['question'] for item in questions]

    frozen['question_basis']['known_questions'] = [questions[0]['probe']]
    with pytest.raises(RuntimeError, match='coverage_candidate_set_changed_in_preparation'):
        asyncio.run(replay.plan(frozen))


@pytest.mark.parametrize(
    ('options', 'error'),
    [
        (['--twenty-rounds'], 'twenty_rounds_requires_verified_jd_and_saved_input'),
        (['--verified-jd', '.private/jd'], 'verified_context_requires_twenty_rounds_and_agent_role'),
        (['--twenty-rounds', '--verified-jd', '.private/jd', '--context-role', 'data-platform'],
         'verified_context_requires_twenty_rounds_and_agent_role'),
        (['--twenty-rounds', '--verified-jd', '.private/jd', '--official-reference-receipt', '.private/ref.json'],
         'official_reference_receipt_requires_verified_jd'),
    ],
)
def test_verified_twenty_round_context_rejects_mixed_or_unverified_inputs(controller, monkeypatch, capsys, options, error):
    monkeypatch.setattr(sys, 'argv', ['check-experience-pairs', '--out', '.private/not-used',
                                      '--context-validation', *options])
    with pytest.raises(SystemExit) as failure:
        controller['main']()
    assert failure.value.code == 2
    assert error in capsys.readouterr().err


def test_planner_rejects_changed_effective_jd_before_model(controller):
    planner = controller['VerifiedJdPlanner'](
        None, None, None, None, None, None, expected_jd='Official source text.')
    frozen = {'target': {'kind': 'user_jd'}, 'question_basis': {'text': 'Changed text.'}}
    with pytest.raises(controller['PlanningFailed'], match='verified_jd_effective_input_changed'):
        asyncio.run(planner.plan(frozen))


def test_archived_reference_reuses_only_a_successful_matching_probe(controller, tmp_path):
    topic = 'langchain-structured-output'
    entry = controller['CATALOG'][topic]
    path = tmp_path / 'receipt.json'
    result = {
        'status': 'retrieved', 'topic': topic, 'attempted_gets': 1, 'model_http': 0,
        'url': entry.url, 'diagnostic': {'http_status': 200},
        'source': {'id': topic, 'title': entry.title, 'url': entry.url,
                   'excerpt': entry.locator + ' use a compatible strategy.',
                   'content_sha256': 'a' * 64, 'fetched_at': '2026-11-26T10:00:00Z'},
    }
    path.write_text(json.dumps(result), encoding='utf-8')
    reader, evidence = controller['load_official_reference_receipt'](path, tmp_path, topic)
    assert reader.status == 'retrieved'
    assert evidence['receipt_sha256'] == sha256(path.read_bytes()).hexdigest()
    assert asyncio.run(reader.lookup(topic)) == {'status': 'lookup_limit'}
    assert reader.citation(topic, result['source']['excerpt'])['content_sha256'] == 'a' * 64

    result['source']['url'] = 'https://unlisted.invalid/other'
    path.write_text(json.dumps(result), encoding='utf-8')
    with pytest.raises(ValueError, match='official_receipt_not_reusable'):
        controller['load_official_reference_receipt'](path, tmp_path, topic)
