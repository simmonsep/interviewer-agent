<div align="center">

<br />

<h1>Interview Workbench · 求职面试工作台</h1>

<p>
  <strong>Evidence-Grounded Multi-Stage Interview Agents — Observable, Evaluated & Local-First</strong><br />
  本地优先、证据可追溯、全链路可观测的多阶段求职面试 Agent 工作台。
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
  <img src="https://img.shields.io/badge/stack-FastAPI%20%7C%20LangGraph%20%7C%20React%2019%20%7C%20Tauri-2563eb?style=flat-square" alt="Stack" />
  <img src="https://img.shields.io/badge/gates-1419%20offline%20%2B%20257%20full%20passed-15803d?style=flat-square" alt="Gates" />
</p>

<p>
  <a href="#-核心界面与特性">界面与特性</a> ·
  <a href="#-实证评测与工程护栏">实证评测</a> ·
  <a href="#️-系统架构">系统架构</a> ·
  <a href="#-快速启动">快速启动</a> ·
  <a href="docs/USER_GUIDE.md">用户指南</a> ·
  <a href="docs/DEPLOYMENT.md">容器部署</a> ·
  <a href="docs/ROADMAP.md">路线图</a>
</p>

<br />

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/06-dark-mode.png" />
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/01-workbench-hero.png" />
  <img alt="Interview Workbench 主工作台（自动适配 Editorial Pine 浅色 / Warm Obsidian 深色）" src="docs/assets/screenshots/01-workbench-hero.png" width="100%" />
</picture>

</div>

---

## ✨ 核心界面与特性

**状态归 SQL、证据可回溯、费用硬控闸、绝不擅自代答或自动投递。** 支持内置 `Java 后端 / AI 应用` 与 **`general` 通用自建岗位**，默认提供免费演练模式，支持公网 API 与**本地回环 Ollama 免 Key** 运行。

### 1. 多阶段求职驾驶舱 & 对话式协调器（`Ctrl K` / `⌘K`）
- **极简双栏驾驶舱**：主栏聚焦**一面 → 二面 → 三面 → 综合复盘**紧凑阶段条与冻结训练计划；右栏聚合累计练习、进行中场次与目标归档/恢复；运行详情与原始输入按需从右侧抽屉滑出，次要边界说明收纳进 `ⓘ` 气泡。
- **顶部「问 Agent」浮窗**：随时一句话安排改简历、查岗或模拟面试，确认前绝不自动开场或扣费。

<div align="center">
  <img alt="顶部 Agent 会话助手浮窗" src="docs/assets/screenshots/02-agent-chatbot.png" width="96%" />
</div>

### 2. 沉浸式面试间（跨面去重 + 面试 Wiki v2 + 复盘导出）
- **纯净问答 + 伴随讲解**：作答区专注题面与草稿保护，右侧独立承接教练讲解与题源说明；结束即可一键导出 / 复制 Markdown 复盘笔记。
- **服务端强护栏**：跨面主问去重（`question_already_asked_in_process`）、二面能力路由、高信号跨轮交接（≤3 条）、长场 `question_id → answer_id` 回溯与模式隔离防泄漏。

<div align="center">
  <img alt="沉浸式多阶段面试间与教练伴随栏" src="docs/assets/screenshots/03-interview-room.png" width="96%" />
</div>

### 3. 全链路可观测性瀑布流、Prompt 注册与多模型对比（`v1.0`）
- **内置 Trace 瀑布流甘特图**：按 `0s..Ns` 精确展示 `context.compile → LLM → tool → validate → repair → commit` 单步耗时、Token、工具参数键名与上下文大小；支持可选 **OTLP / Jaeger**（`docker-compose.observability.yml`）。
- **Prompt 版本指纹 & 多模型对比**：5 个核心系统 Prompt 自动以 `prompt_id@vN · sha256` 绑定至每条 Trace 与 Eval 报告，并按模型聚合成功率、P50/P95 延迟与成本。

<div align="center">
  <img alt="Agent Trace 瀑布流甘特图与多模型性能成本对比" src="docs/assets/screenshots/04-observability-waterfall.png" width="96%" />
</div>

### 4. 零编造简历证据库 & 个人数据脱敏备份
- 支持 **PDF / DOCX / Markdown (`.md`) / TXT** 导入与图片型 PDF 友好引导；每条简历改写经 `claim_guard` 逐句溯源原文，杜绝编造经历。
- 支持 **BossHunter 本机环回只读连接器**（默认关闭，仅 `127.0.0.1` GET）及**个人数据一键脱敏导出 / 单事务幂等恢复**（0 密钥、0 密码）。

<div align="center">
  <img alt="材料来源、已确认事实与简历生成" src="docs/assets/screenshots/05-materials-resume.png" width="96%" />
</div>

---

## 🧪 实证评测与工程护栏

坚持**“离线确定性门禁 → 受控实模 → 匿名人工双评”**，未达门槛的实验诚实保留为可关闭开关：

| 评测维度 | 核心结果 | 当前生产策略 |
| :--- | :--- | :--- |
| **E1 · 多阶段与跨轮交接** | `B vs D`（高信号交接 ≤3 条）双盲 **3/3 一致判 D 2 胜 1 平**；封存留出岗位 C 跨面重复 **0/11**、阶段真实性 **11/11 一致** | 多阶段与高信号交接启用；外部业务画像保持实验开关 |
| **E2 · RAG 七臂离线消融** | 108 题多岗位语料（25.9% 强干扰）+ 12 语料外负查询 + INT8 E5：准入混合（`R4A`）NDCG@5 `+15.7pp` 且 0 误报，但 Recall@5 增量（`+0.0301`）未过 `+0.05` 门槛 | **诚实保留 `R2`（词面+外置 `concepts.json`+考点准入）为默认** |
| **E2 · 8 节点 Wiki 漏斗** | `W0/W1/W2` 三臂实模与人工双评 **4/4 全票判 W2 胜**，`L8` 引文回指完整度 **1.0**、账本 **0 未匹配 HTTP** | 已发布 Wiki 作为合法候选平等竞争 |
| **v1.0 · 统一 Eval Harness** | 64 样本离线基准量化 `Tool Selection`、`Tool Arguments（Recovery=1.0）`、`TSR`、`Faithfulness`，联同 `R0/R1/R2` 与 5 个 Prompt 指纹收口至 `suite_report` | 锁定 `benchmarks/eval-baseline-v1.0.json` 接入 PR CI 防回退 |
| **容错、限流与 FinOps** | 多模型代码块/尾逗号归一化 + `{429,502,503}` 账本内受控退避（20 项混沌套件全绿）；FastAPI + Nginx 双层防刷限流；16 场突发 P95 `11.56 s` | `BudgetedTransport` 硬闸 + 个人可调费用上限（`0.2–50` 元） |

---

## 🏗️ 系统架构

```mermaid
flowchart LR
    U["Web H5 / Tauri Desktop<br/>(React 19 + Vite)"] --> GW["Nginx / Caddy<br/>(HTTPS · SSE · limit_req)"]
    GW --> API["FastAPI API<br/>(Auth · RateLimit · Obs · Backup)"]
    API --> PG[("PostgreSQL<br/>(001–060 Migrations + Ledger)")]
    API --> RD[("Redis Streams<br/>(Queue / Lease / Wakeup)")]
    RD --> WK["Async Workers<br/>(Prep / Interview / Career / Materials)"]
    WK --> LG["LangGraph Harness<br/>(Checkpointer · 32 KiB Trim · Repair)"]
    LG --> BT["BudgetedTransport<br/>(Retry · Normalizer · Hard Caps)"]
    BT --> PG
```

---

## 🚀 快速启动

> 完整配置（本地 Ollama 免 Key、自建岗位 `concepts.json`、BossHunter 连接）见 [用户指南](docs/USER_GUIDE.md)；生产容器化部署（`Dockerfile` + `docker-compose.prod.yml` + Nginx/Caddy HTTPS + GHCR CI/CD）见 [容器部署指南](docs/DEPLOYMENT.md)。

### 1. 本地两步启动（推荐，默认免费 `scripted` 演练模式）

```bash
# 第一步：启动本地 PostgreSQL + Redis 并完成首次初始化（迁移 001–060）
docker compose up -d
python -m interview_agent.storage.provision --root .
python -m interview_agent.storage --config .private/postgres/migration.json --root .
python -m interview_agent.interview_prep.checkpointer --owner-config .private/postgres/migration.json --runtime-role py_interview_app
python -m interview_agent.worker.provision --root .
pnpm --dir apps/web install --frozen-lockfile

# 第二步：一条命令并行拉起 API + Web + 核心 Worker（访问 http://127.0.0.1:5174）
python scripts/dev-up.py
# 启用真实模型或全量 Worker：python scripts/dev-up.py --provider live --all-workers
```

### 2. 离线验证与 Eval 门禁

```bash
pytest -q -m "not postgres and not redis" backend/tests
python -m interview_agent.evaluation.suite_report --compare benchmarks/eval-baseline-v1.0.json --fail-on-regression
pnpm --dir apps/web typecheck && pnpm --dir apps/web build
```

<details>
<summary>📦 Windows x64 桌面安装包与旧库升级排障（点击展开）</summary>

Windows x64 NSIS 安装包与 `SHA256SUMS.txt` 随 [GitHub Release](https://github.com/simmonsep/interviewer-agent/releases) 发布（当前用户安装，依赖 WebView2 与本机 PG/Redis）。升级前在源码根目录执行一次幂等迁移即可升至最新 `060_goal_archiving.sql`：

```powershell
.\.venv\Scripts\python.exe -m interview_agent.storage --config .private/postgres/test-migration.json --root .
.\.venv\Scripts\python.exe -m interview_agent.interview_prep.checkpointer --owner-config .private/postgres/test-migration.json --runtime-role py_interview_app
```

</details>

---

## 🔖 版本演进

| 版本 | 核心里程碑 |
| :--- | :--- |
| **`v1.0.1`**（当前） | FastAPI 滑动窗口 + Nginx 双层防刷限流、Caddy 自动 HTTPS 模板、GitHub Actions GHCR 镜像自动构建发布（1419 离线 + 257 全量全绿）。 |
| **`v1.0.0`** | Agent Trace 瀑布流甘特图与 Prompt SHA-256 注册、64 样本 4 项指标 + `suite_report` PR CI 防回退门禁、多模型容错与 20 项混沌套件、多阶段 `Dockerfile` + `docker-compose.prod.yml`、目标归档（迁移 `060`）与脱敏备份恢复。 |
| **`v0.9.0`** | 通用自建角色 `general`（迁移 `058`）、HR 招聘类型适配、本地回环 Ollama 免 Key 与个人预算/超时解耦（迁移 `059`）、`.md/.txt` 简历上传、复盘导出 Markdown、`scripts/dev-up.py` 一键启动与离线 PR CI。 |
| **`v0.8.0`** | BossHunter 本机环回只读连接器（迁移 `057`）+ 面栈出题形式画像（Beta 开关，默认 `off`）。 |
| **`v0.7.0`** | 多阶段面试主线（一面 → 二面 → 三面 → 综合复盘，迁移 `055`–`056`）、E2 RAG/Wiki 评测与主链加固。 |
| **`v0.6.x`** | 初始公开桌面预览、公开面经来源追溯（迁移 `054`）、Worker 退避优化与 Editorial Pine H5 前端改版。 |

---

## 📄 开源许可

原创部分采用 [MIT License](LICENSE) 开源；第三方依赖声明见 [NOTICE.md](docs/third-party/NOTICE.md)。
