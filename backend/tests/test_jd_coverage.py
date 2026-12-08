from interview_agent.interview_prep.planning import normalize_plan
from interview_agent.interviews.catalog import pack
from interview_agent.interviews.generated_questions import question_topics
from interview_agent.interviews.jd_coverage import (
    JD_INPUT_CHAR_LIMIT, include_generated, job_description, next_topics, planning_requirements,
    preference_matches, project, requirements,
)


def test_selected_job_projection_keeps_both_sections_and_original_quotes():
    duties = '维护 React 工作台和 FastAPI 流式接口。' + '服务稳定性。' * 500
    qualifications = '熟悉计算机网络和 PostgreSQL 事务。' + '开发经验。' * 500
    text, truncated = job_description({'requirements': 'legacy'}, {
        'responsibilities': duties, 'requirements': qualifications,
    })
    clauses = requirements(text, {})
    assert len(text) <= JD_INPUT_CHAR_LIMIT and len(text) >= JD_INPUT_CHAR_LIMIT - 20 and truncated
    assert text.endswith('。')  # F07Z-276: never end inside a sentence
    assert clauses[0]['section'] == 'responsibility' and 'React' in clauses[0]['quote']
    assert any(item['section'] == 'required' and 'PostgreSQL' in item['quote'] for item in clauses)
    assert all(text[item['start']:item['end']] == item['quote'] for item in clauses)


def test_duty_truncation_stops_at_a_complete_duty_line():
    """F07Z-276: Crexi's r8 was cut to "...helps convert successful prototypes "."""
    duties = '\n'.join(f'Duty {index} ships a complete capability.' for index in range(300))
    requirements = 'Five years of production Python experience.'
    text, truncated = job_description({'requirements': 'legacy'}, {
        'responsibilities': duties, 'requirements': requirements,
    })
    assert truncated and len(text) <= JD_INPUT_CHAR_LIMIT
    assert requirements in text
    duty_block = text.split('\n任职要求\n')[0].split('\n', 1)[1]
    duties_kept = duty_block.split('\n')
    assert duties_kept and all(line.endswith('.') for line in duties_kept)
    assert duties_kept[-1].startswith('Duty ') and duties_kept[-1].endswith('capability.')


def test_multiple_preferences_reorder_equal_priority_without_replacing_core_topics():
    jd = '岗位职责\n维护数据库事务。\n维护 FastAPI 服务。\n维护 React 页面。\n加分项\n熟悉 Django。'
    rows = requirements(jd, {})
    for row in rows:
        row['candidates'][row['id']] = 'jd_generated'
    assert preference_matches(rows, ['React', 'fastapi', 'Go']) == ['Go']
    preview = planning_requirements(rows)
    assert [row['id'] for row in preview] == ['r2', 'r3', 'r1', 'r4']
    assert [row['id'] for row in preview if row.get('user_preferred')] == ['r2', 'r3']
    assert [row['id'] for row in next_topics(rows, [{'topic_id':'r2'}])] == ['r3', 'r1', 'r4']
    assert preference_matches(rows, ['Django']) == []
    assert [row['id'] for row in next_topics(rows, [])][-1] == 'r4'


def test_generic_http_or_schema_overlap_is_adjacent_not_core():
    """F07Z-193: HTTP/API and schema words alone must not claim a multi-capability clause."""
    topics = pack('ai-application')['topics']
    rows = requirements(
        'What You Bring\n'
        '- Comfort with async Python, HTTP APIs, and streaming protocols (SSE, webhooks).\n'
        '- Experience with data validation and schema design (Pydantic, JSON Schema).', topics)
    async_row = next(row for row in rows if row['quote'].startswith('Comfort'))
    assert 'http-idempotency' not in async_row['candidates']
    assert async_row['adjacent']['http-idempotency'] == 'role_pack'
    schema_row = next(row for row in rows if row['quote'].startswith('Experience'))
    assert 'agent-tools' not in schema_row['candidates']
    assert schema_row['adjacent']['agent-tools'] == 'role_pack'


def test_explicit_idempotency_requirement_keeps_the_topic_core():
    topics = pack('ai-application')['topics']
    rows = requirements('任职要求\n- 具备接口幂等与重试后的业务去重经验。', topics)
    assert rows[0]['candidates']['http-idempotency'] == 'role_pack'


def test_a_salary_clause_does_not_match_a_topic_by_a_generic_verb():
    topics = pack('ai-application')['topics']
    rows = requirements(
        'Preferred\n- The salary range is set based on multiple considerations including '
        'business needs and market demands.', topics)
    assert not any(row['candidates'] or row['adjacent'] for row in rows)


def test_adjacent_sources_are_reported_but_not_counted_as_coverage():
    topics = pack('ai-application')['topics']
    rows = requirements(
        'What You Bring\n- Comfort with async Python, HTTP APIs, and streaming protocols (SSE, webhooks).',
        topics)
    row = project(rows, [{'topic_id': 'http-idempotency', 'kind': 'base'}])[0]
    assert row['planned_sources'] == [] and row['adjacent_sources'] == ['role_pack']
    assert row['asked_count'] == 0 and row['asked_adjacent_count'] == 1


def test_headings_and_comma_lists_keep_complete_source_clauses_and_offsets():
    text = (
        "What You'll Do\n"
        "- Build concurrent API tooling, with retries and observability.\n"
        "## 任职要求：精通 Python；熟悉 SSE 和 Pydantic。\n"
        "**Nice to Have**\n- Familiarity with Terraform."
    )
    rows = requirements(text, {})
    assert [(row['section'], row['quote']) for row in rows] == [
        ('responsibility', 'Build concurrent API tooling, with retries and observability.'),
        ('required', '精通 Python'),
        ('required', '熟悉 SSE 和 Pydantic'),
        ('preferred', 'Familiarity with Terraform.'),
    ]
    assert all(text[row['start']:row['end']] == row['quote'] for row in rows)
    assert rows == requirements(text, {})


def test_planning_preview_is_bounded_without_truncating_the_coverage_table():
    text = 'Nice to Have\n- Familiarity with Terraform.\nRequired qualifications\n' + '\n'.join(
        f'- Validate datasets for protocol {index}.' for index in range(15)
    )
    rows = requirements(text, {})
    preview = planning_requirements(rows)
    assert len(rows) == 16
    assert len(preview) == 12
    assert all(item['section'] == 'required' for item in preview)
    assert 'Terraform' in project(rows)[0]['quote']

    longer = requirements('职责：\n' + '\n'.join(f'- {index} ' + ('并行任务、故障定位，' * 19) + '数据核对' for index in range(12)), {})
    assert len(longer) == 12
    assert sum(len(row['quote']) for row in planning_requirements(longer)) <= 12 * 120
    assert '数据核对' in planning_requirements(longer[:1])[0]['quote']


def test_employer_expectations_and_bonus_headings_gate_planning():
    jd = ('What you will do:\n- Develop MCP servers and clients.\n'
          'What we expect from you:\n- Proficiency in Python.\n'
          'Will be a plus:\n- Experience with AI evaluation and observability tools.')
    rows = requirements(jd, {})
    assert [(row['section'], row['importance']) for row in rows] == [
        ('responsibility', 'core'), ('required', 'core'), ('preferred', 'optional'),
    ]
    planner = planning_requirements(rows)
    assert [row['must_cover'] for row in planner] == [True, True, False]
    assert all(jd[row['start']:row['end']] == row['quote'] for row in rows)


def test_generated_questions_can_anchor_the_tool_and_framework_clauses():
    """F07Z-193 review: both reviews found these two JD directions completely uncovered."""
    text = ("What You'll Do\n"
            "Write the tools agents use: API integrations with Pydantic validation, "
            "exercise search over local databases, structured workout submission.\n"
            "What You Bring\n"
            "Experience with LangChain/LangGraph or similar agent frameworks.")
    rows = requirements(text, pack('ai-application')['topics'])
    proposals = [
        {'title': '运动检索接口', 'question': '你会怎样为运动检索设计可校验的提交结构？',
         'target_quote': 'exercise search over local databases', 'kind': 'scenario',
         'difficulty': 'intermediate'},
        {'title': 'Agent 框架实现', 'question': 'LangGraph 的状态与重试边界应该放在哪一层？',
         'target_quote': 'Experience with LangChain/LangGraph or similar agent frameworks.',
         'kind': 'knowledge', 'difficulty': 'advanced'},
    ]
    plan = normalize_plan({'generated_questions': proposals},
                          {'question_basis': {'text': text}, 'jd_coverage': rows})
    covered = include_generated(rows, [item.model_dump() for item in plan.generated_questions], 'user_jd')
    assert [row['id'] for row in covered if row['candidates']] == [rows[0]['id'], rows[1]['id']]
    assert all(row['candidates'] and set(row['candidates'].values()) == {'jd_generated'} for row in covered)


def test_planning_preview_marks_only_uncovered_core_requirements():
    """F07Z-193 review: the planner must be able to see which clauses still need a question."""
    rows = requirements(
        '岗位职责\n- 开发工具调用与结果合并\n- 设计离线评测与判分\n加分项\n- 熟悉 Terraform', {})
    rows[0]['candidates']['agent-tools'] = 'role_pack'
    preview = {item['quote']: item for item in planning_requirements(rows)}
    assert preview['开发工具调用与结果合并']['must_cover'] is False
    assert preview['设计离线评测与判分']['must_cover'] is True
    assert preview['熟悉 Terraform']['must_cover'] is False


def test_inline_bonus_and_background_do_not_become_required_skills():
    jd = ('任职要求\n熟练使用 Python 或 Go，Kubernetes 经验优先，了解 Linux。\n'
          '掌握 SQL，熟悉 HTTP 和 TCP。\nDocker 用于部署。\n'
          '加分项：精通 Terraform。\nRequired Qualifications\n3+ years building React apps.\n'
          'Familiarity with Rust is a plus.')
    rows = requirements(jd, {})
    assert [(row['quote'], row['importance']) for row in rows] == [
        ('熟练使用 Python 或 Go', 'core'), ('Kubernetes 经验优先', 'optional'), ('了解 Linux', 'standard'),
        ('掌握 SQL', 'core'), ('熟悉 HTTP 和 TCP', 'core'), ('Docker 用于部署', 'standard'),
        ('精通 Terraform', 'optional'), ('3+ years building React apps.', 'core'),
        ('Familiarity with Rust is a plus.', 'optional'),
    ]
    assert all(jd[row['start']:row['end']] == row['quote'] for row in rows)
    assert {row['id'] for row in planning_requirements(rows) if row['must_cover']} == {'r1','r4','r5','r8'}


def test_a_duplicate_skill_prefers_the_explicit_required_statement():
    text = '加分项\n熟悉 SQL。\n任职要求\n熟悉 SQL。'
    row, = requirements(text, {})
    assert row['importance'] == 'core' and row['start'] == text.rfind('熟悉 SQL')


def test_recommendations_prioritize_unasked_core_with_candidates_and_count_followups_separately():
    rows = requirements('加分项\n容器管理\n岗位职责\n事务验证；并行调度；协议恢复', {})
    for row, identity in zip(rows, ('bonus', 'transactions', 'async', None)):
        if identity:
            row['candidates'][identity] = 'jd_generated'
    history = [{'topic_id': 'transactions', 'kind': 'base'}, {'topic_id': 'transactions', 'kind': 'probe'}]
    assert [item['quote'] for item in next_topics(rows, history)] == ['并行调度', '容器管理']
    covered = project(rows, history)
    assert covered[1]['asked_count'] == 2 and covered[1]['followup_count'] == 1
    assert covered[-1]['asked_count'] == 0 and covered[-1]['planned_sources'] == []


def test_an_id_disambiguates_a_repeated_quote_only_when_the_frozen_row_supports_it():
    text = 'Ship agents with structured output. Experience with structured output. Monitor service failures.'
    rows = requirements(text, {})
    proposal = {'title': '可验证输出', 'question': '模型不支持原生模式时怎样保证输出形状？',
                'target_quote': 'structured output'}
    scope = {'question_basis': {'text': text}, 'jd_coverage': rows}

    def generated(requirement_id):
        plan = normalize_plan({'generated_questions': [{**proposal, 'target_requirement_id': requirement_id}]}, scope)
        return [question.model_dump() for question in plan.generated_questions]

    unnamed, matching, wrong = generated(''), generated(rows[0]['id']), generated(rows[2]['id'])
    assert question_topics(unnamed, 'user_jd').keys() == question_topics(matching, 'user_jd').keys()
    assert not any(row['candidates'] for row in include_generated(rows, unnamed, 'user_jd'))
    assert [row['id'] for row in include_generated(rows, matching, 'user_jd') if row['candidates']] == [rows[0]['id']]
    assert wrong[0]['target_requirement_id'] == ''
    assert not any(row['candidates'] for row in include_generated(rows, wrong, 'user_jd'))


def test_a_list_lead_in_does_not_become_a_core_requirement():
    """F07Z-276: "A typical day may include:" was r1/core and inflated must_cover."""
    text = ('岗位职责\nA typical day may include:\n'
            'Design and implement multi-step agentic workflows with LangGraph.\n'
            '任职要求\nExperience with retrieval pipelines and embeddings.')
    rows = requirements(text, {})
    assert [row['quote'] for row in rows] == [
        'Design and implement multi-step agentic workflows with LangGraph.',
        'Experience with retrieval pipelines and embeddings.',
    ]
    assert [row['importance'] for row in rows] == ['core', 'core']
    assert all(text[row['start']:row['end']] == row['quote'] for row in rows)


def test_a_comma_inside_parentheses_keeps_one_requirement_together():
    """F07Z-276: the parenthetical list was split into r16/r17 and lost "is a plus"."""
    text = ('任职要求\nComfortable operating in ambiguity; experience designing LLM evaluation '
            'pipelines (offline evals, production monitoring, human-in-the-loop annotation) is a plus.')
    rows = requirements(text, {})
    assert len(rows) == 2
    assert rows[0]['quote'] == 'Comfortable operating in ambiguity'
    assert rows[1]['quote'] == ('experience designing LLM evaluation pipelines (offline evals, '
                                'production monitoring, human-in-the-loop annotation) is a plus.')
    assert rows[1]['importance'] == 'optional'
    assert all(text[row['start']:row['end']] == row['quote'] for row in rows)


def test_a_colon_heading_with_content_on_the_same_line_is_still_split():
    rows = requirements('任职要求：熟悉 SSE 与 Pydantic；了解 Terraform。', {})
    assert [row['quote'] for row in rows] == ['熟悉 SSE 与 Pydantic', '了解 Terraform']
