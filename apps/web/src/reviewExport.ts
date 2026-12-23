// Pure Markdown formatting of the structured reviews the API already returned.
// Only fields that really exist are written: no score, no invented remark, no
// default text for a missing value. No fetch and no model call happen here.

export interface InterviewReviewExport {
  goalTitle?: string | null;
  mode?: string | null;
  modeLabel?: string | null;
  modeNote?: string | null;
  state?: string | null;
  statusLabel?: string | null;
  completion?: { title?: string; detail?: string } | null;
  facts?: { questions?: number; answers?: number; assisted?: number; observations?: number;
    unreviewed?: number; stopReason?: string | null } | null;
  answers?: { index: number; question: string; answer: string | null; assisted?: boolean;
    source?: string | null; strategyTitle?: string | null }[];
  modelSummary?: string | null;
  observations?: { id: string; label: string; summary: string; answer_quote?: string;
    evidence_quote?: string; evidence_id?: string; correction?: string | null }[];
  publicReferences?: { title: string; url: string; quote: string }[];
  experienceReferences?: { title: string; url: string; quote: string }[];
  next?: { description?: string; primary?: string; secondary?: string } | null;
}

interface AttemptExport {
  attempt_no?: number;
  observations?: Record<string, number>;
  observation_items?: { id: string; label: string; summary: string }[];
  stage_dimensions?: Record<string, string>;
}

export interface StageReviewExport {
  status?: string | null;
  stages?: { display_name: string; stage_key?: string; status: string; attempts?: AttemptExport[] }[];
}

const text = (value: unknown): string =>
  typeof value === 'string' ? value.trim() : '';

const number = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) ? value : null;

function blockquote(value: unknown): string[] {
  const body = text(value);
  return body ? body.split(/\r?\n/).map(line => `> ${line}`) : [];
}

export function interviewReviewMarkdown(review: InterviewReviewExport): string {
  const lines: string[] = [`# ${text(review.goalTitle) || '面试复盘'}`, ''];
  const meta = [text(review.statusLabel), text(review.modeLabel)].filter(Boolean);
  if (text(review.completion?.title)) {
    meta.push(text(review.completion?.title));
    if (text(review.completion?.detail)) meta.push(text(review.completion?.detail));
  }
  if (meta.length) lines.push(`_${meta.join(' · ')}_`, '');
  if (text(review.modeNote)) lines.push(...blockquote(review.modeNote), '');

  const facts = review.facts;
  if (facts) {
    const rows: [string, number | null][] = [
      ['题目', number(facts.questions)], ['回答', number(facts.answers)],
      ['答题观察', number(facts.observations)], ['已辅导', number(facts.assisted)],
      ['未形成观察', number(facts.unreviewed)]];
    const present = rows.filter(([, value]) => value !== null);
    if (present.length) {
      lines.push('## 本次结果', '');
      lines.push(...present.map(([label, value]) => `- ${label}：${value}`));
      if (text(facts.stopReason)) lines.push(`- 结束原因：${text(facts.stopReason)}`);
      lines.push('');
    }
  }
  if (text(review.modelSummary)) lines.push('## 本场摘要', '', text(review.modelSummary), '');

  const answers = review.answers ?? [];
  if (answers.length) {
    lines.push(`## 你的作答（${answers.length} 题）`, '');
    for (const item of answers) {
      lines.push(`### 第 ${item.index} 题`, '', text(item.question), '');
      if (item.answer !== null && item.answer !== undefined) {
        lines.push(...blockquote(item.answer), '');
      } else {
        lines.push('_这一题没有作答。_', '');
      }
      const origin = [text(item.source) && `来源：${text(item.source)}`,
        text(item.strategyTitle) && `追问策略：${text(item.strategyTitle)}`]
        .filter(Boolean).join(' · ');
      if (origin) lines.push(`_${origin}_`, '');
      if (item.assisted) lines.push('_已辅导。_', '');
    }
  }

  const observations = review.observations ?? [];
  if (observations.length) {
    lines.push('## 复盘 · 事实与观察', '');
    for (const item of observations) {
      lines.push(`### 观察 · ${text(item.label) || '未标注'}`, '');
      if (text(item.summary)) lines.push(text(item.summary), '');
      if (text(item.correction)) lines.push(`_已撤回：${text(item.correction)}_`, '');
      if (text(item.answer_quote)) {
        lines.push('**引用 A · 你的回答原文**', '', ...blockquote(item.answer_quote), '');
      }
      if (text(item.evidence_quote)) {
        const id = text(item.evidence_id);
        lines.push(`**引用 B · 参考来源摘录${id ? ` · ${id}` : ''}**`, '',
          ...blockquote(item.evidence_quote), '');
      }
    }
  }

  for (const [title, items] of [['本场题目引用的官方资料', review.publicReferences ?? []],
    ['本场题目参考的公开面经', review.experienceReferences ?? []]] as const) {
    if (!items.length) continue;
    lines.push(`## ${title}`, '');
    for (const item of items) {
      const link = text(item.url) ? `[${text(item.title) || text(item.url)}](${text(item.url)})`
        : text(item.title);
      lines.push(`- ${link}`);
      if (text(item.quote)) lines.push(...blockquote(item.quote).map(line => `  ${line}`));
    }
    lines.push('');
  }

  if (review.next && (text(review.next.description) || text(review.next.primary)
    || text(review.next.secondary))) {
    lines.push('## 下一步', '');
    if (text(review.next.description)) lines.push(text(review.next.description), '');
    const actions = [text(review.next.primary), text(review.next.secondary)].filter(Boolean);
    if (actions.length) lines.push(...actions.map(action => `- ${action}`));
    lines.push('');
  }
  return lines.join('\n').replace(/\n{3,}/g, '\n\n').trimEnd() + '\n';
}

export function stageReviewMarkdown(review: StageReviewExport): string {
  const lines: string[] = ['# 多阶段综合复盘', ''];
  if (text(review.status)) lines.push(`_流程状态：${text(review.status)}_`, '');
  const stages = review.stages ?? [];
  if (!stages.length) {
    lines.push('_还没有可读的阶段记录。_');
    return lines.join('\n') + '\n';
  }
  for (const stage of stages) {
    lines.push(`## ${text(stage.display_name) || text(stage.stage_key) || '阶段'}`,
      '', `_状态：${text(stage.status) || '未知'}_`, '');
    const attempts = stage.attempts ?? [];
    if (!attempts.length) {
      lines.push('_还没有面试记录。_', '');
      continue;
    }
    for (const attempt of attempts) {
      lines.push(`### 第 ${number(attempt.attempt_no) ?? 1} 次`, '');
      const counts = Object.entries(attempt.observations ?? {})
        .filter(([, value]) => number(value) !== null);
      if (counts.length) lines.push(...counts.map(([label, value]) => `- ${label}：${value}`));
      for (const item of attempt.observation_items ?? []) {
        lines.push(`- **${text(item.label) || '观察'}**：${text(item.summary)}`);
      }
      const dimensions = Object.entries(attempt.stage_dimensions ?? {});
      if (dimensions.length) {
        lines.push('', '| 维度 | 状态 |', '| --- | --- |',
          ...dimensions.map(([name, value]) => `| ${name} | ${value} |`));
      }
      lines.push('');
    }
  }
  return lines.join('\n').replace(/\n{3,}/g, '\n\n').trimEnd() + '\n';
}

// Browser-only helpers; the offline test imports only the two formatters above.
export function downloadMarkdown(filename: string, content: string): void {
  const blob = new Blob([content], {type: 'text/markdown;charset=utf-8'});
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

export async function copyMarkdown(content: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(content);
    return true;
  } catch {
    return false;
  }
}
