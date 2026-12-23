"""I-09: the concept catalog is external, extensible and never fatal."""
import json

import pytest

from interview_agent.question_banks import ranking
from interview_agent.question_banks.contracts import BankDocument, BankItem, normalized_document


@pytest.fixture(autouse=True)
def _restore_catalog():
    yield
    ranking.reload_concepts()


def test_the_builtin_catalog_keeps_every_original_group():
    assert set(ranking._CONCEPTS) >= {'java', 'go', 'rest-api', 'python-async', 'graph-workflow',
                                     'retrieval-evaluation', 'graph-memory', 'graph-interrupt',
                                     'workflow-recovery'}
    assert 'graph-memory' in ranking.teaching_concepts('LangGraph 检查点与会话状态')
    assert 'graph-interrupt' in ranking.teaching_concepts('LangGraph 中断恢复与人工确认')
    assert 'java' in ranking.teaching_concepts('Java 并发与 JVM')


def test_a_custom_role_group_extends_both_concepts_and_jd_coverage(tmp_path, monkeypatch):
    path = tmp_path / 'concepts.json'
    path.write_text(json.dumps({'concepts': {
        'frontend': [r'\breact\b', r'(?:组件|状态管理|前端)']}}, ensure_ascii=False),
        encoding='utf-8')
    monkeypatch.setenv(ranking.CONCEPTS_PATH_ENV, str(path))
    loaded = ranking.reload_concepts()
    assert 'frontend' in loaded and 'graph-memory' in loaded  # overlay, not replacement
    assert 'frontend' in ranking.teaching_concepts('React 前端状态管理')

    from interview_agent.interviews.jd_coverage import requirements
    topics = {'frontend-state': {'title': 'React 状态管理', 'base': '组件状态与渲染顺序'}}
    rows = requirements('熟悉 React 前端状态管理', topics)
    assert rows and any('frontend-state' in row['candidates'] for row in rows)


def test_an_invalid_overlay_degrades_instead_of_crashing(tmp_path, monkeypatch):
    broken = tmp_path / 'broken.json'
    broken.write_text('{not json', encoding='utf-8')
    monkeypatch.setenv(ranking.CONCEPTS_PATH_ENV, str(broken))
    assert 'graph-memory' in ranking.reload_concepts()

    bad_regex = tmp_path / 'bad-regex.json'
    bad_regex.write_text(json.dumps({'concepts': {'broken': ['(unclosed'], 'frontend': ['\\breact\\b']}}),
                         encoding='utf-8')
    monkeypatch.setenv(ranking.CONCEPTS_PATH_ENV, str(bad_regex))
    loaded = ranking.reload_concepts()
    assert 'broken' in loaded and 'broken' not in ranking._CONCEPT_MATCHERS
    assert 'frontend' in ranking.teaching_concepts('React 组件')


def test_import_adds_deterministic_tags_without_touching_author_tags():
    item = BankItem(item_id='redis-1', roles=['java-backend'], title='Redis 缓存与锁',
                    question='Redis 缓存击穿时怎样加锁并保证幂等？', tags=['我的标签'])
    document = normalized_document(BankDocument(name='私有库', items=[item]))
    tags = document['items'][0]['tags']
    assert tags[0] == '我的标签' and len(tags) > 1
    assert 'redis' in tags
    assert document['items'][0]['question'] == item.question
    assert document['items'][0]['title'] == item.title

    rich = BankItem(item_id='rich-1', roles=['java-backend'], title='并发',
                    question='volatile 足够吗？', tags=['一', '二', '三'])
    assert normalized_document(BankDocument(name='私有库', items=[rich]))['items'][0]['tags'] == ['一', '二', '三']
