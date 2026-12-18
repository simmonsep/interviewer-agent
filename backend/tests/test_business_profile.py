"""Node 2: the business profile is deterministic, evidence-carrying and scope-aware."""
from interview_agent.business_profile import build, digest

TARGET = {'title': 'AI 客服实习',
          'requirements': '开发 FastAPI 接口。\n维护 React 前端。\n熟悉 PostgreSQL 事务。',
          'snapshot_id': 'snap-1', 'source_url': 'https://jobs.example/1',
          'content_sha256': 'a' * 64}


def source(number, department=None, quote='负责智能客服 Agent 的工具链'):
    return {'id': f'00000000-0000-0000-0000-00000000000{number}', 'department': department,
            'target_quote': quote, 'excerpt': quote + ' 原文',
            'source_id': f'mj-{number}', 'url': f'https://mianstack.com/{number}',
            'excerpt_sha256': 'b' * 64, 'fetched_at': None}


def test_department_source_produces_department_facts():
    profile = build(TARGET, [source(1, department='智能客服部')])
    department = [fact for fact in profile['facts'] if fact['scope'] == 'department']
    assert department and department[0]['department'] == '智能客服部'
    assert department[0]['source_row_id'] and department[0]['evidence']['excerpt_sha256']
    assert any('部门来源可用' in item['statement'] for item in profile['inferences'])
    assert profile['simulated'] == []


def test_without_department_falls_back_to_company():
    profile = build(TARGET, [source(1)])
    assert all(fact['scope'] == 'company' for fact in profile['facts'])
    assert any('回退到公司级' in item['statement'] for item in profile['inferences'])
    assert profile['simulated'] == []


def test_jd_only_uses_marked_simulated_conditions():
    profile = build(TARGET, [])
    assert [fact['id'] for fact in profile['facts']] == ['jd-1']
    assert profile['inferences'] == []
    assert profile['simulated']
    assert all(item['label'].startswith('模拟') for item in profile['simulated'])
    assert all(item['basis'] == ['jd-1'] for item in profile['simulated'])


def test_a_direction_only_target_still_gets_simulated_conditions():
    profile = build({'kind': 'direction', 'direction': 'Java 后端'}, [])
    assert profile['facts'][0]['id'] == 'jd-1'
    assert profile['simulated'] and profile['simulated'][0]['source'] == 'jd_only'


def test_the_summary_carries_one_bounded_excerpt():
    from interview_agent.business_profile import summary
    row = {'content': build(TARGET, [source(1, department='智能客服部')]),
           'schema_version': 'business-profile-v1', 'version': 2, 'content_sha256': 'e' * 64}
    text = summary(row)
    assert '部门事实 1' in text and '智能客服部' not in text
    assert '负责智能客服 Agent 的工具链' in text
    assert len(text) < 220


def test_content_hash_is_stable_and_sensitive():
    assert digest(build(TARGET, [source(1)])) == digest(build(TARGET, [source(1)]))
    assert digest(build(TARGET, [source(1)])) != digest(build(TARGET, [source(1, department='智能客服部')]))
