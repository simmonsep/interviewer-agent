<div align="center">

<br />

<h1>Interview Workbench · 求职面试工作台</h1>

<p>
  <strong>Evidence-Grounded Multi-Stage Interview Agents on Your Desktop</strong><br />
  本地优先、证据可追溯的多阶段求职面试 Agent 工作台 —— 从岗位研究、零编造简历整理，到一面 / 二面 / 三面模拟面试与全链路复盘。
</p>

<p>
  <a href="https://github.com/simmonsep/interviewer-agent/releases">
    <img src="https://img.shields.io/badge/release-v1.0.1-115e59?style=flat-square" alt="Release v1.0.1" />
  </a>
  <a href="https://github.com/simmonsep/interviewer-agent/actions/workflows/pr-checks.yml">
    <img src="https://github.com/simmonsep/interviewer-agent/actions/workflows/pr-checks.yml/badge.svg" alt="PR Checks" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/license-MIT-0f766e?style=flat-square" alt="MIT License" />
  </a>
  <img src="https://img.shields.io/badge/backend-FastAPI%20%7C%20LangGraph%20%7C%20PostgreSQL%20%7C%20Redis-2563eb?style=flat-square" alt="Backend Stack" />
  <img src="https://img.shields.io/badge/frontend-React%2019%20%7C%20Vite%20%7C%20Tauri%20%7C%20H5-7c3aed?style=flat-square" alt="Frontend Stack" />
  <img src="https://img.shields.io/badge/offline%20%2B%20full%20gates-1419%20%2B%20257%20passed-15803d?style=flat-square" alt="Gates Passed" />
</p>

<p>
  <a href="#-核心特性与界面展示">核心特性</a> ·
  <a href="docs/USER_GUIDE.md">用户指南</a> ·
  <a href="docs/DEPLOYMENT.md">容器部署</a> ·
  <a href="#-实证评测与工程护栏">实证评测</a> ·
  <a href="#️-系统架构与目录结构">系统架构</a> ·
  <a href="#️-本地源码启动">一键启动</a> ·
  <a href="#-版本演进">版本演进</a> ·
  <a href="docs/ROADMAP.md">路线图</a>
</p>

<br />

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/06-dark-mode.png" />
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/01-workbench-hero.png" />
  <img alt="Interview Workbench 主工作台界面（自动适配深浅色模式）" src="docs/assets/screenshots/01-workbench-hero.png" width="100%" />
</picture>

</div>

---

<details>
<summary>📖 目录 / Table of Contents</summary>

- [✨ 核心特性与界面展示](#-核心特性与界面展示)
  - [1. 三栏求职驾驶舱与对话式协调器](#1-三栏求职驾驶舱与对话式协调器)
  - [2. 多阶段沉浸式面试间（一面 → 二面 → 三面 → 综合复盘）](#2-多阶段沉浸式面试间一面--二面--三面--综合复盘)
  - [3. 岗位研究、条件对照与可追溯简报](#3-岗位研究条件对照与可追溯简报)
  - [4. 零编造材料证据库与简历追溯时间线](#4-零编造材料证据库与简历追溯时间线)
  - [5. Editorial Pine & Warm Obsidian · H5 三端双主题](#5-editorial-pine--warm-obsidian--h5-三端双主题)
- [🧪 实证评测与工程护栏](#-实证评测与工程护栏)
- [🏗️ 系统架构与目录结构](#️-系统架构与目录结构)
- [📦 Windows x64 桌面预览与数据库升级](#-windows-x64-桌面预览与数据库升级)
- [⌨️ 本地源码启动](#️-本地源码启动)
- [✅ 测试与验证](#-测试与验证)
- [🔖 版本演进](#-版本演进)
- [📄 开源许可与第三方声明](#-开源许可与第三方声明)

</details>

---

## ✨ 核心特性与界面展示

Interview Workbench 不是一个套壳聊天框，而是一套**状态归 SQL、证据可回溯、费用硬控闸、绝不擅自代答或自动投递**的本地求职工程系统。默认提供免费的本地脚本演示模式，真实大模型与外部连接器均由用户显式开启并提供自己的 API Key 与预算上限。

### 1. 三栏求职驾驶舱与对话式协调器

> **从模糊求职意向到冻结训练计划，一眼看清本轮决策与上下文。**

- **三栏协同布局**：左侧展示协调器运行轨迹与原始输入；居中主舞台以 Spotlight 卡片呈现本轮冻结训练计划（题量、JD 核心考点覆盖、关联简历版本、本场重点考什么与题源构成条）；右侧伴随栏汇总累计练习、进行中场次与目标切换。
- **顶部「问 Agent」浮窗会话（`Ctrl K` / `⌘K`）**：随时一句话下达任务（改简历、找岗位、准备模拟面试），确认前绝不自动开场或扣费。

<div align="center">
  <img alt="顶部 Agent 会话助手浮窗" src="docs/assets/screenshots/02-agent-chatbot.png" width="96%" />
</div>

<br />

### 2. 多阶段沉浸式面试间（一面 → 二面 → 三面 → 综合复盘）

> **还原真实招聘节奏：技术基础与项目 → 技术深度与陌生场景迁移 → 业务/主管综合面 → 综合复盘。**

- **纯净问答主舞台 + 伴随讲解栏**：作答区专注题面与回答，支持快捷键提交与本地草稿保护；右侧独立承接陪练教练讲解、题源说明与模式锁定信息，彻底告别杂乱堆叠。
- **服务端跨面去重 & 二面能力路由**：在服务端准入层拦截同流程前序阶段已问主问（`question_already_asked_in_process`），二面按深度能力契约让高质量场景 Wiki 与深度场景题同桶公平竞争。
- **高信号跨轮交接（≤3 条）**：连续模式仅向后序阶段传递未解决的高信号缺口；独立评价模式与 HR 预设严格隔离前轮答案与观察。

<div align="center">
  <img alt="沉浸式模拟面试间与陪练伴随栏" src="docs/assets/screenshots/03-interview-room.png" width="96%" />
</div>

<br />

### 3. 岗位研究、条件对照与可追溯简报

> **每条岗位要求都回指 JD 原文，不脑补、不虚构企业内部架构。**

- **三张清晰 L1 主卡片**：顶部「岗位简报」呈现已选目标、顶部单行「待核验提示」条、等高双栏「岗位要求 & JD 技能词」以及默认折叠的「来源与完整原文」；下方提供标准网格**条件对照表**（绿色 `符合声明` / 琥珀 `缺证/待核验` / 珊瑚红 `冲突`）。
- **弹窗式自建 JD 编辑与手风琴岗位列表**：候选岗位默认折叠不刷屏，编辑 JD 采用居中模态弹窗，支持绑定不同简历版本并一键开练。
- **连接器显式开关**：公开面经（含面栈匿名目录）、官方文档核验、**本机 BossHunter 只读岗位源**（仅限 `127.0.0.1` / `localhost` 环回对接外部运行的 `bosshunter web`，零源码拷贝、零自动投递）与 **面经出题形式参考（Beta）** 均在「设置 → 连接器」独立授权开关，默认关闭。

<div align="center">
  <img alt="岗位研究与条件对照界面" src="docs/assets/screenshots/04-job-research.png" width="96%" />
</div>

<br />

### 4. 零编造材料证据库与简历追溯时间线

> **后续简历改写只基于你确认过的真实经历，每一条产出都可追回原文。**

- **输入 → 加工 → 产出 → 追溯 4 步闭环**：支持 PDF / DOCX 导入与 Markdown 粘贴；「已确认依据」按中文语义标签沉淀事实；「智能整理与改写」与「原文直接导入（0 模型调用）」左右双路径清晰分列。
- **简历与岗位时间线**：将简历版本、岗位绑定、面试场次与申请记录按时间轴串联，点击「查看」直达原文引文与关联观察（空态自动提供 4 节点虚线示例预览）。

<div align="center">
  <img alt="材料与简历及时间线界面" src="docs/assets/screenshots/05-materials-resume.png" width="96%" />
</div>

<br />

### 5. Editorial Pine & Warm Obsidian · H5 三端双主题

> **桌面端（≥1280px）· 平板端（750–1279px）· 手机端 H5（<750px）一套代码自适应。**

- 浅色 **宣纸松墨（Editorial Pine）** 与深色 **曜石雾松（Warm Obsidian）** 双主题一键切换，WCAG AA 对比度校验。
- 手机端自动切换为底部导航栏 + Bottom Sheet 抽屉，面试答题时自动进入全屏沉浸态。

<div align="center">
  <img alt="曜石雾松深色模式工作台" src="docs/assets/screenshots/06-dark-mode.png" width="96%" />
</div>

---

## 🧪 实证评测与工程护栏

本项目坚持**“先离线确定性门禁、再受控实模、最后匿名人工双评”**，不预设任何策略一定有效，所有未达门槛的实验均诚实保留为可关闭开关：

| 评测层级 | 核心机制与验证结果 | 当前生产策略 |
| --- | --- | --- |
| **E1 · 多阶段与跨轮交接** | 同版本 A/B/D 实模 + 人工双评：`B vs D`（高信号未解决缺口交接 ≤3 条）两位评审 **3/3 一致判 D 2 胜 1 平**；独立留出岗位 C 终评：跨面主问重复 **0/11**、阶段真实性 **11/11 一致** | 多阶段与高信号交接启用；外部业务画像保持可关闭实验开关 |
| **E2 · RAG 七臂离线消融** | 108 题多岗位语料（25.9% 强干扰负例）+ 24 正 / 12 语料外 Zero-Relevant 负查询 + 锁定 INT8 E5（ONNX CPU）：纯向量无准入误报 86 次，准入+混合（R4A）将 NDCG@5 提升 +15.7pp 且 0 误报，但 Recall@5 增量（+0.0301）未达预注册 +0.05 门槛 | **诚实保留 `R2`（词面+别名+考点准入）为默认** |
| **E2 · 8 节点 Wiki 漏斗与三臂实模** | `L1 语料 → L8 完整出处回指` 全链路血缘追踪；W0 空库 / W1 私有库 / W2 已发布 Wiki 三臂实模与人工双评 **4/4 全票判 W2 胜**，`L8` 完整度 **1.0**、跨面重复 **0**、传输层与账本 **0 未匹配 HTTP** | Wiki 放行为合法候选（不赋予无条件优先权） |
| **面经出题形式画像（Beta）** | 确定性聚合 Schema + 原创问法模板；`off vs on` 实模人工双评 **`win + tie`**（零倒退、费用略省 3.7%）；支持设置页三档切换（`off / shadow / on`）与 5 类自动回退 | 默认保持 `off`（Beta 可手动开启） |
| **可靠性与 FinOps 护栏** | S01–S12 安全/撤回竞态回归、多模型畸形工具参数归一化 + `{429,502,503}` 账本内受控退避重试与 20 项混沌套件、32 KiB 确定性上下文裁剪、BossHunter/OTLP 回环 SSRF 护栏 | 单 Worker 16 场短突发 P95 压降至 `11.56 s`；严格预算硬闸与 0 重复扣费 |
| **统一 Eval Harness & 可观测性（`v1.0`）** | 64 样本离线基准集量化 `Tool Selection`、`Tool Arguments（First-Pass / Post-Repair / Recovery=1.0）`、`Task Success Rate`、`Faithfulness`，联同 E2-A `R0/R1/R2` 与 5 个 Prompt SHA-256 指纹收口至 `suite_report` CLI；PR CI 锁定基线防回退 | 内置设置页 **Trace 瀑布流甘特图**、用户级 Token/费用统计、多模型 P50/P95 延迟对比与可选 OTLP/Jaeger 导出 |

---

## 🏗️ 系统架构与目录结构

```mermaid
flowchart LR
    U["Web H5 / Tauri Desktop<br/>(React 19 + Vite)"] --> API["FastAPI API<br/>(Auth / Boundary / Routes)"]
    API --> PG[("PostgreSQL<br/>(001–060 Migrations + Ledger)")]
    API --> RD[("Redis Streams<br/>(Queue / Lease / Wakeup)")]
    RD --> WK["Async Workers<br/>(Prep / Interview / Career / Materials)"]
    WK --> LG["LangGraph Harness<br/>(Checkpointer / Store / Context Trim)"]
    LG --> BT["BudgetedTransport<br/>(Hard Caps / KNOWN-UNKNOWN Ledger)"]
    WK --> PG
```

| 目录 | 说明 |
| --- | --- |
| `backend/` | FastAPI API、PostgreSQL 迁移（`001`–`060`）、Redis Streams Worker、LangGraph 编排、Prompt 注册与可观测性、连接器适配器与 E1/E2/`suite_report` 评测模块 |
| `apps/web/` | React + TypeScript + Vite H5 三端通用前端（Editorial Pine / Warm Obsidian 主题）与 Playwright 验收测试 |
| `apps/desktop/` | Windows Tauri 桌面宿主与 Python sidecar 集成 |
| `benchmarks/` | 离线评测基准集（含 `interview-recall-v0.2` 108 题多岗位语料与 `wiki-replay-holdout-v0.1`） |
| `fixtures/` | 合成测试夹具、题库样例与评估输入（含 `evaluation/real-jobs/sealed/` 留出样本） |
| `scripts/` | 本机环境初始化、桌面构建/打包与联调校验脚本 |
| `docs/` | 路线图（`ROADMAP.md`）、展示截图与第三方开源许可证声明（`third-party/`） |

---

## 📦 Windows x64 桌面预览与数据库升级

安装包、SHA-256 和第三方声明随 [GitHub Release](https://github.com/simmonsep/interviewer-agent/releases) 发布（Windows x64 安装包已同步升级至 `v0.9.0`，与源码主线完全一致）。安装程序为当前用户安装，依赖 WebView2 和本机 PostgreSQL / Redis，使用外置配置。

<details>
<summary>🛠️ 首次初始化、从旧版本升级数据库及 <code>42501</code> 权限排障（点击展开）</summary>

### 首次初始化与升级数据库

**安装包不自带迁移文件，宿主启动时也不会自动迁移**。首次使用或升级前，请在源码目录执行以下两条幂等命令（可将库升至最新迁移 `060_goal_archiving.sql` 并初始化 LangGraph `checkpoint` schema）：

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m interview_agent.storage --config .private/postgres/test-migration.json --root .
& $py -m interview_agent.interview_prep.checkpointer --owner-config .private/postgres/test-migration.json --runtime-role py_interview_app
```

将 `.private/postgres/test.json` 复制为设置目录下的 `api.json`，将 `.private/redis/test-worker.json` 复制为 `worker.json`（默认设置目录为 `%LOCALAPPDATA%\dev.simmonsep.interview.probe\settings`）。安装版会启动本地 API 和 Worker（默认端口 `3100`）。

### 旧库报 `42501 permission denied for schema pg_catalog`

表示 `checkpoint`（或 `memory`）schema 的属主不是配置里的 owner。先只读核对：

```sql
SELECT nspname, nspowner::regrole AS owner, nspacl FROM pg_namespace
 WHERE nspname IN ('checkpoint', 'memory') ORDER BY 1;
SELECT has_schema_privilege('py_interview_app', 'checkpoint', 'USAGE') AS checkpoint_usage,
       has_schema_privilege('py_interview_app', 'memory', 'USAGE') AS memory_usage;
```

按结果二选一（均保留已有数据）：
- **由合法属主补权限**：用 `checkpoint` / `memory` 实际属主连接重跑第二条初始化命令，或手动授予 `USAGE` 及各表 `SELECT, INSERT, UPDATE, DELETE`；
- **迁到新建库**：在全新库上执行上面两条初始化命令。

</details>

---

## ⌨️ 本地源码启动

前置依赖：Git、Docker Desktop、PowerShell、Node 24.19 系列与 pnpm 11.25（脚本会自动安装锁定版本的 Python 与 `uv`）。

### 1. 初始化依赖与本地数据库

```powershell
.\scripts\bootstrap-python.ps1
$py = ".\.venv\Scripts\python.exe"
& $py -m interview_agent.storage.provision --root .
& $py -m interview_agent.storage --config .private/postgres/migration.json --root .
& $py -m interview_agent.interview_prep.checkpointer --owner-config .private/postgres/migration.json --runtime-role py_interview_app
& $py -m interview_agent.worker.provision --root .
pnpm --dir apps/web install --frozen-lockfile
```

### 2. 一键启动 API、前端与后台 Worker（推荐）

完整配置说明（含本地 Ollama 免 Key、自建岗位 `concepts.json` 扩展与 BossHunter 连接）见 [用户使用指南](docs/USER_GUIDE.md)。

```powershell
# 第一步：启动本地 PostgreSQL + Redis（如尚未运行）
docker compose up -d

# 第二步：一条命令并行拉起 API + Web 工作台 + 核心 Worker（默认免费 scripted 演练模式）
.\.venv\Scripts\python.exe scripts/dev-up.py

# 启用真实模型或全量 Worker：
# .\.venv\Scripts\python.exe scripts/dev-up.py --provider live --all-workers
```

启动后访问 `http://127.0.0.1:5174`（API 健康检查 `http://127.0.0.1:3100/health`），`Ctrl+C` 自动清理全部子进程。如需手动分终端启动，可展开下方命令。

<details>
<summary>手动分终端启动命令（点击展开）</summary>

```powershell
# 终端 1：后端 API（健康检查 http://127.0.0.1:3100/health · OpenAPI http://127.0.0.1:3100/docs）
.\.venv\Scripts\python.exe -m interview_agent.api --config .private/postgres/app.json

# 终端 2：Web 工作台（访问 http://127.0.0.1:5174）
pnpm --dir apps/web dev

# 终端 3–4（核心准备与面试链路，默认免费 scripted 模式）
.\.venv\Scripts\python.exe -m interview_agent.interview_prep.worker --config .private/redis/worker.json --provider scripted
.\.venv\Scripts\python.exe -m interview_agent.interviews.worker --config .private/redis/worker.json --provider scripted

# 可选（模糊目标协调、材料整理、岗位研究）
.\.venv\Scripts\python.exe -m interview_agent.career.worker --config .private/redis/worker.json --provider scripted
.\.venv\Scripts\python.exe -m interview_agent.materials.worker --config .private/redis/worker.json --provider scripted
.\.venv\Scripts\python.exe -m interview_agent.career.research_worker --config .private/redis/worker.json --provider scripted
```

</details>

---

## ✅ 测试与验证

```powershell
# 离线契约与单测（无需 PG/Redis）
.\.venv\Scripts\python.exe -m pytest -q backend/tests/test_interview_wiki_contract.py backend/tests/test_oc30r3_browser_assets.py backend/tests/test_interview_experiences.py -m "not postgres and not redis"
node apps/web/tests/browser-lookup.test.cjs

# 前端类型检查与构建
pnpm --dir apps/web typecheck
pnpm --dir apps/web build
```

可选的浏览器端到端验收位于 `apps/web/tests/{oc18-materials-surface,public-sources-panel,workbench-full-flow,multistage-flow,multistage-sequence}.mts`，可通过 `python -m interview_agent.evaluation.browser_session` 在隔离测试库上以 `scripted` 模式运行。

---

## 🔖 版本演进

| 版本 / Tag | 核心里程碑 |
| --- | --- |
| **`v1.0.1`**（当前 `main`） | **线上双层防刷限流、自动 HTTPS 与 CI/CD 镜像发布**：新增纯标准库 FastAPI 分级滑动窗口限流中间件（`api/rate_limit.py`：`auth/expensive/default` + `429 Retry-After` + `X-RateLimit-*` + `/health` 豁免）、Nginx `limit_req_zone` 双层防刷、Caddy 自动 HTTPS/SSE 反向代理样例（`deploy/Caddyfile.example`）以及 GitHub Actions 自动构建并推送 GHCR 工作流（`.github/workflows/docker-publish.yml`）。离线 pytest **1419 passed** + 全量 38 文件 **257 passed / 0 failed**。 |
| **`v1.0.0`** | **企业级 Agent 可观测性、统一 Eval Harness、多模型混沌韧性、容器化交付与数据生命周期**：① **可观测性与 Prompt 版本注册**：`prompts/registry.py`（5 个核心 Prompt SHA-256 自动打进 Span）、`observability.py` 敏感键三层脱敏与可选 OTLP/Jaeger 导出（`docker-compose.observability.yml`）、3 个只读查询 API 与设置页 **Trace 瀑布流甘特图 / 多模型 P50·P95 延迟与成本对比看板**；② **统一 Eval Harness & CI 质量门禁**：新增 64 样本离线评测集量化 `Tool Selection`、`Tool Arguments（First-Pass/Post-Repair/Recovery）`、`TSR`、`Faithfulness`，收口至 `evaluation.suite_report` CLI 并锁定基线接入 PR CI 防回退；③ **多模型容错与生产容器化**：`response_normalizer.py` 容错代码块/尾逗号、`BudgetedTransport` `{429,502,503}` 账本内受控退避重试与 20 项混沌测试套件、多阶段 `Dockerfile` + `docker-compose.prod.yml` + Nginx SSE 代理样例 + `docs/DEPLOYMENT.md`；④ **长期求职数据管理**：目标软归档/恢复（迁移 `060`）与白名单脱敏个人数据一键导出/单事务幂等恢复。 |
| **`v0.9.0`** | **面向开源大众的通用化与体验升级**：① 全链路引入通用自建角色 `general`（迁移 `058`、纯方法论兜底题包、外置可扩展 `concepts.json`、停用词与轻量英文词形归一化）及 HR 话术适配实习/校招/社招；② 本地回环 Ollama 免 Key 放行 + 个人请求超时（15–300 s）与费用保护上限解耦（迁移 `059`）；③ 简历新增 `.md` / `.txt` 上传与图片 PDF 友好指引；④ 前端新增演练模式顶栏徽章、单场/综合复盘一键导出 Markdown、Provider 快捷预设与首次 3 步引导卡；⑤ 补齐 `docker-compose.yml`、跨平台一键启动器 `scripts/dev-up.py`、GitHub Actions 离线 PR CI、长场 `question_id→answer_id` 回溯、正式面试 `source_session_id` 隔离纵深与全错误码 `repair_hint` 契约。 |
| **`v0.8.0`** | **BossHunter 本机环回连接器 + 面栈出题形式画像（Beta）合入正式主线**：新增默认关闭的 `bosshunter-local` 只读环回连接器（迁移 `057`、严格 `127.0.0.1`/`localhost` SSRF 护栏、零外部源码拷贝、岗位快照自动去重并打通多阶段面试）；正式合入面栈出题形式画像并在设置页提供「面经出题形式参考（Beta）」三档开关（`off / shadow / on`，默认 `off`）。全量 38 文件 pytest **257 passed / 0 failed**。 |
| **`v0.7.0`** | **多阶段面试主线 + E2（RAG & Wiki）评测与主链加固**：新增一面 → 二面 → 三面 → 综合复盘（迁移 `055`–`056`）、服务端跨面主问去重、二面深度场景能力路由、高信号跨轮交接（≤3 条）、8 节点 Wiki 复用漏斗、S01–S12 安全竞态回归、冻结题面修复载荷与 32 KiB 确定性上下文裁剪（32 文件 pytest **217 passed / 0 failed**）。默认检索策略保持 `R2`，外部业务画像保持可关闭实验开关。 |
| **`v0.6.1`** | 桌面预览升级：公开面经来源追溯（迁移 `054`）、LangGraph Checkpointer、单 Worker 16 场短突发空闲退避优化（P95 `23.3 s → 11.56 s`）与 Editorial Pine H5 三端前端改版。 |
| **`v0.6.0`** | 初始公开桌面预览版：单场模拟面试、材料整理与零编造简历草稿、岗位研究、题库与强预算账本基础能力。 |

---

## 📄 开源许可与第三方声明

本项目原创部分采用 [MIT License](LICENSE) 开源；第三方依赖和资料适用各自条款，详见 [第三方声明](docs/third-party/NOTICE.md)。[后续路线图](docs/ROADMAP.md)
