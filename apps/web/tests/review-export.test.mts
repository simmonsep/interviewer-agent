// Offline contract test of the pure Markdown formatters (no browser, no model).
//   node apps/web/tests/review-export.test.mts
import assert from 'node:assert/strict';
import {interviewReviewMarkdown, stageReviewMarkdown} from '../src/reviewExport.ts';

const single = interviewReviewMarkdown({
  goalTitle: '数据平台实习面试复盘', mode: 'scripted', modeLabel: '脚本演示',
  modeNote: '本次复盘仅整理作答记录，不提供真实能力评价。', state: 'ready',
  statusLabel: '复盘可查看',
  completion: {title: '已完成', detail: '4 题全部作答'},
  facts: {questions: 4, answers: 4, observations: 3, assisted: 0, unreviewed: 1,
    stopReason: 'question_limit'},
  answers: [{index: 1, question: 'Kafka 重复消费如何幂等？', answer: '我用位点加幂等键。',
    source: '你的题库', strategyTitle: null},
  {index: 2, question: '从未作答的题', answer: null}],
  modelSummary: '本场围绕数据平台工作展开。',
  observations: [{id: 'obs-1', label: '需继续追问', summary: '还缺并发写入的例子。',
    answer_quote: '我用位点加幂等键。', evidence_quote: '幂等消费需要业务键。',
    evidence_id: 'ref-1'}],
  publicReferences: [{title: 'Kafka 文档', url: 'https://example.invalid/kafka',
    quote: '幂等生产者说明。'}],
  next: {description: '下一步可以记录投递。', primary: '记录一次投递', secondary: '另开一场'},
});

assert.match(single, /^# 数据平台实习面试复盘/);
assert.match(single, /_复盘可查看 · 脚本演示 · 已完成 · 4 题全部作答_/);
assert.match(single, /## 本次结果/);
assert.match(single, /- 题目：4/);
assert.match(single, /- 结束原因：question_limit/);
assert.match(single, /## 本场摘要/);
assert.match(single, /## 你的作答（2 题）/);
assert.match(single, /> 我用位点加幂等键。/);
assert.match(single, /_这一题没有作答。_/);
assert.match(single, /### 观察 · 需继续追问/);
assert.match(single, /\*\*引用 B · 参考来源摘录 · ref-1\*\*/);
assert.match(single, /\[Kafka 文档\]\(https:\/\/example\.invalid\/kafka\)/);
assert.match(single, /## 下一步/);
assert.doesNotMatch(single, /undefined|null|NaN/);

const stage = stageReviewMarkdown({
  status: 'IN_PROGRESS',
  stages: [{display_name: '一面 · 技术基础', stage_key: 'tech-1', status: 'COMPLETED',
    attempts: [{attempt_no: 1, observations: {'需继续追问': 1},
      observation_items: [{id: 'o-1', label: '需继续追问', summary: '并发写入的例子没有展开'}],
      stage_dimensions: {basics_accuracy: 'supported'}}]},
  {display_name: '二面 · 技术深度', stage_key: 'tech-2', status: 'READY', attempts: []}],
});

assert.match(stage, /^# 多阶段综合复盘/);
assert.match(stage, /_流程状态：IN_PROGRESS_/);
assert.match(stage, /## 一面 · 技术基础/);
assert.match(stage, /### 第 1 次/);
assert.match(stage, /- 需继续追问：1/);
assert.match(stage, /- \*\*需继续追问\*\*：并发写入的例子没有展开/);
assert.match(stage, /\| basics_accuracy \| supported \|/);
assert.match(stage, /## 二面 · 技术深度/);
assert.match(stage, /_还没有面试记录。_/);

const sparse = interviewReviewMarkdown({goalTitle: null, answers: [], observations: [],
  facts: null, next: null});
assert.equal(sparse, '# 面试复盘\n');

const sparseStage = stageReviewMarkdown({});
assert.match(sparseStage, /^# 多阶段综合复盘/);
assert.match(sparseStage, /_还没有可读的阶段记录。_/);

console.log('PASS review export: single, stage, sparse');
