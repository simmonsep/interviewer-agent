# 面栈面经 · 出题形式标注试点（mianstack-question-annotation-v0.1）

## 用途

存放**已审过的**面试问法标注记录（JSONL，一行一场面试），供确定性聚合脚本生成统计表与版本化画像。
Schema 见 `backend/src/interview_agent/evaluation/mianstack_schema.py`（版本 `mianstack-annotation-v1`）。

## 隐私与来源

- 只记录**题型标签、结构字段与极短证据定位**，绝不写入原帖正文、简历、答案、账号或登录信息。
- 原始面经文本留在获准阅读的本机环境；ECS 与本仓库只接收审过的标签。
- 公司、岗位、轮次用通用名称；不写作者身份。
- 任何记录都必须先确认原帖可回看、许可允许使用。

## 当前内容

`pilot.jsonl` 是**合成夹具**（不是真实抓取）：6 条局部试点，`completeness=partial`、
`question_order=unknown`，用来验证「完整场次为 0 时类型频率输出 `null`、画像保持未启用」的规则。

## 加入真实样本

1. 由两人分别标注，再复核主类型、能否串成追问、完整性三个分歧点。
2. 用 `validate()` 校验；`partial` 不得声称题序已确认。
3. 追加到 `pilot.jsonl`（或新文件），跑聚合脚本看统计与画像版本是否更新。
