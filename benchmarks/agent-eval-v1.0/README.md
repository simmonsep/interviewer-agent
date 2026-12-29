# agent-eval-v1.0 · 核心 Agent 离线评测样本集

纯合成数据（无任何真实用户隐私），由 `backend/tests/test_agent_metrics.py` 校验。
引擎在 `backend/src/interview_agent/evaluation/agent_metrics.py`，所有判定都复用产品代码：

- 面试决策：`interviews.contracts.validate_decision` 与真实的 `ScriptedInterviewer`；
- 简历改写：`materials.claim_guard`（与草稿门禁同一实现）；
- 岗位研究：`career.sources.parse_detail`（真实端点解析器）；
- repair 词汇：`interviews.agent.REPAIR_GUIDANCE`。

## 文件与 schema

`cases.jsonl` 每行一条样本，`case_id` 唯一（`xx-NN`），`metric` ∈
`tool_selection | tool_arguments | task_success | faithfulness`，`scenario` ∈
`interview_opening | interview_followup | interview_natural_end | material_rewrite | job_research`。

| metric | 必需字段 | 判定方式 |
| --- | --- | --- |
| `tool_selection` | `available_tools`、`expected_tool`、`calls` | accuracy=首次调用即期望工具；wrong_tool_rate=不在本场工具集中的调用占比；redundant_call_rate=连续重复调用占比 |
| `tool_arguments` | `scope`、`first_submission`，可选 `repaired_submission` | 用真实契约校验首次提交；失败后按 repair_hint 重提，统计 first_pass / post_repair / recovery 与 error_breakdown |
| `task_success` | `expect`（及场景字段） | 面试场景用真实脚本 Agent 的决策 + 契约校验；材料场景用 claim_guard；研究场景用 parse_detail |
| `faithfulness` | `kind`：`resume`（`rewrite`、`source`）或 `citation`（`scope`、`observation`） | 简历=claim_guard 无违规；引文=真实契约接受 observation；汇总 overall |

`scope` 是构建参数字典（`build_scope(**spec)`）：`role`、`answer`、`asked`、`max_questions`、
`facts`、`bank`、`mode`。

## 分布

每项指标 16 条，共 64 条；含正例与典型负例（选错/冗余工具、冻结题面篡改触发 Repair、
重复题号、缺字段、简历夸大、伪造引文与出处）。

## 当前实跑（`verify/run_metrics.py`）

| 指标 | 值 |
| --- | --- |
| Tool Selection accuracy / wrong / redundant | 0.5625 / 0.0385 / 0.1923 |
| Tool Arguments first-pass / post-repair / recovery | 0.25 / 0.5 / 1.0 |
| Task Success overall | 0.8125 |
| Faithfulness overall（resume / citation） | 0.4375（0.5 / 0.375） |

TSR 的口径是「协议成功」：agent 的决策既符合期望、又通过真实契约校验（负例则应当被拒绝）。
数值只代表这 64 条合成样本上的行为，不代表真实模型能力。
