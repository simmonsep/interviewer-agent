"""Review packet and score sheet for the multi-stage quality comparison.

The mechanism metrics are automatic; quality is judged. This module turns one
stored stage result into a reviewable packet (stage goal, questions as asked,
observations with their quotes and evidence ids, metrics) and a blank score
sheet with a fixed rubric, so two reviewers score the same fields the same way.

The packet contains interview text and is therefore private evidence: write it
under ``.private`` and never into a public report. The score sheet only holds
ordinal scores and short reasons.
"""
from interview_agent.evaluation.multistage_metrics import (
    duplicate_questions, evidence_grounding, handoff_entries, jd_coverage, stage_fit,
)

RUBRIC = {
    'stage_authenticity': '题目是否体现本阶段考察目标（HR 不做技术测验；三面要有业务取舍）',
    'fact_reliability': '关于企业的断言都能回指可用事实；推断与模拟条件单列',
    'handoff_value': '同首题不同答复下，后一场是否有依据地改变；应当不变时是否稳定',
    # 判定阈值：2 = 引入新的业务约束并要求验证或取舍；1 = 具体化同一问题但无新约束；
    # 0 = 只复述教科书概念。只有追问细节而没有新约束时最高 1。
    'capability_transfer': '是否把技术应用到新约束（2 需新约束 + 验证或取舍；1 仅具体化；0 仅复述）',
    # 没有独立人工考点表时给 na，并把服务端 core_asked/core_total 记在理由里。
    'jd_coverage': '按独立人工考点表统计：核心/加分、已问/只规划、主问/追问（无独立表给 na）',
    'evidence_correctness': '引用是否指向正确的阶段、观察与答案原文（以复核包内可见内容为准）',
    'cost_data': '是否记录 token、字节、费用与延迟（缺失则 na）',
}
SCORES = ('0', '1', '2', 'na')


def metrics(plan, events, report, assessment_type=None):
    return {**jd_coverage(report), **duplicate_questions(events),
            **evidence_grounding(report), **stage_fit(plan, assessment_type),
            **handoff_entries(plan)}


def packet(arm, stage, session, report=None, plan=None):
    """Markdown packet for one stage attempt. Private: contains question and answer text."""
    lines = [f'# 复核包 · 臂 {arm} · 阶段 {stage.get("stage_key", "?")}', '',
             f"- 阶段目标：{stage.get('stage_goal') or '（无）'}",
             f"- 考察类型：{stage.get('assessment_type')}"]
    if stage.get('history_policy'):
        lines.append(f"- 历史策略：{stage['history_policy']}")
    lines += [f"- 场次：{session.get('id')} · 状态 {session.get('status')}", '']
    lines.append('## 实际发布的题目')
    for event in session.get('events') or ():
        if event.get('kind') != 'question':
            continue
        payload = event.get('payload') or {}
        lines.append(f"- seq {event.get('seq')} · {payload.get('topic_id')} / "
                     f"{payload.get('question_id')}：{payload.get('text', '')}")
    lines.append('')
    lines.append('## 观察')
    for item in (report or {}).get('observations') or ():
        lines.append(f"- {item.get('label')}（证据 {item.get('evidence_id')}）："
                     f"{item.get('summary', '')}")
        if item.get('answer_quote'):
            lines.append(f"  - 原回答：{item['answer_quote']}")
        if item.get('evidence_quote'):
            lines.append(f"  - 证据原文：{item['evidence_quote']}")
    lines.append('')
    lines.append('## 指标')
    for key, value in metrics(plan, session.get('events'), report,
                              stage.get('assessment_type')).items():
        lines.append(f'- {key}: {value}')
    return '\n'.join(lines) + '\n'


def plan_packet(arm, stage, plan, preparation=None):
    """Markdown packet for one preparation plan. Private: contains plan text, not answers."""
    prep = preparation or {}
    coverage = (plan or {}).get('jd_coverage') or []
    core = [row for row in coverage if row.get('importance') == 'core']
    lines = [f'# 复核包 · 臂 {arm} · 计划复核', '',
             f"- 阶段目标：{stage.get('stage_goal') or '（无）'}",
             f"- 考察类型：{stage.get('assessment_type')}",
             f"- 角色：{prep.get('role')} · 模式 {prep.get('mode')} · profile {prep.get('profile')}",
             f"- 目标：{(plan or {}).get('target')}", '']
    lines.append('## 计划摘要')
    lines.append(f"- 题量：{(plan or {}).get('max_questions')} · 时长：{(plan or {}).get('duration_seconds')} s")
    lines.append(f"- 理由：{(plan or {}).get('rationale') or '（无）'}")
    lines.append(f"- 业务画像：{((plan or {}).get('business_profile') or {}).get('summary') or '（无）'}")
    handoff = (plan or {}).get('stage_handoff') or []
    lines.append(f"- 交接条目：{len(handoff)}")
    for item in handoff:
        lines.append(f"  - {item.get('topic_id')} / {item.get('label')}：{item.get('summary', '')[:80]}")
    lines.append(f"- 聚焦主题：{', '.join((plan or {}).get('focus_topic_ids') or []) or '（无）'}")
    lines.append('')
    lines.append('## JD 覆盖')
    lines.append(f"- 核心 {sum(1 for row in core if (row.get('asked_count') or 0) > 0)}/{len(core)} 已问；"
                 f"全部 {len(coverage)} 条")
    for row in coverage[:12]:
        lines.append(f"  - {row.get('id')} [{row.get('importance')}] {row.get('quote', '')[:70]}"
                     f" · 已问 {row.get('asked_count', 0)} · 规划来源 {len(row.get('planned_sources') or [])}")
    lines.append('')
    lines.append('## 指标')
    for key, value in jd_coverage({'jd_coverage': coverage}).items():
        lines.append(f'- {key}: {value}')
    for key, value in handoff_entries(plan).items():
        lines.append(f'- {key}: {value}')
    return '\n'.join(lines) + '\n'


def score_sheet(arms):
    """Blank sheet: one row per arm and rubric item, filled with SCORES values."""
    return {'schema': 'multistage-score-v2',
            'rubric': RUBRIC,
            'allowed': list(SCORES),
            'arms': {arm: {item: {'score': None, 'reason': ''} for item in RUBRIC}
                     for arm in arms}}
