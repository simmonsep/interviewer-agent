# Interview Workbench · 求职面试工作台

Interview Workbench 是本地运行的求职与技术面试练习应用。你可以从岗位研究出发，选定岗位、整理简历、模拟面试、复盘并记录投递进度。项目提供 Windows 桌面端与 Web 源码入口。

## 体验一轮面试

1. 注册本地账号，创建求职目标，可以直接粘贴 JD。
2. 按 JD 开始完整模拟。可留空让 Agent 综合出题，也可自选重点，支持有简历和无简历两种输入。
3. 选择内置题库或导入自己的题库，生成准备方案并确认开场。侧栏与记录页的「题库」入口统一进入「面试资料」设置页，无求职目标也可管理和导入题库。
4. 回答技术问题、查看复盘。训练材料支持导入、草稿版本与导出；已核实的公开面经片段保留来源目录与实际阅读地址，可在面板中整理为 Wiki 草稿或撤回。

默认使用本地脚本模式演示完整流程。真实模型由使用者显式开启并提供自己的 API Key 和预算。面经搜索是可选连接器，默认关闭，百度千帆和 Brave 分别使用搜索凭据。面经片段为考法线索，自动评分依据来自题库或已核实的评审规则。搜索词按岗位类别和考点生成。简历、JD 正文和回答有各自的模型调用范围。单场面试 Worker 支持决策检查点复用与空闲退避，保留 `--once`、Outbox、ACK、租约、幂等和费用门禁契约。

## Windows x64 桌面预览

安装包、SHA-256 和第三方声明随 [GitHub Release](https://github.com/simmonsep/interviewer-agent/releases) 发布（本次预览为 `0.6.1`）。安装程序为当前用户安装，依赖 WebView2 和本机 PostgreSQL／Redis，使用外置配置。默认脚本模式可以免费体验业务流程。

首次使用可在对应版本的源码目录按下方步骤初始化环境。安装版使用测试数据库配置，先初始化测试库的迁移和 LangGraph checkpoint，再将配置文件放到应用启动页显示的目录。

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m interview_agent.storage --config .private/postgres/test-migration.json --root .
& $py -m interview_agent.interview_prep.checkpointer --owner-config .private/postgres/test-migration.json --runtime-role py_interview_app
```

将 `.private/postgres/test.json` 复制为该目录下的 `api.json`，将 `.private/redis/test-worker.json` 复制为 `worker.json`。默认设置目录为 `%LOCALAPPDATA%\dev.simmonsep.interview.probe\settings`。若已有配置，请先核对地址和版本。安装版会启动自己的本地 API 和 Worker，使用默认端口 3100。

### 升级到 0.6.1：先升级数据库

`0.6.1` 的准备流程会读取 `app.interview_public_sources` 的 `catalog_id`、`catalog_url`、`read_url`（迁移 `054_interview_public_source_provenance.sql`），并使用 LangGraph checkpoint。**安装包不自带迁移文件，宿主启动时也不会自动迁移**；连到落后的库时，准备流程会如实以 `planning_crashed` 停下。因此升级前先在源码目录执行与首次初始化相同的两条命令：

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m interview_agent.storage --config .private/postgres/test-migration.json --root .
& $py -m interview_agent.interview_prep.checkpointer --owner-config .private/postgres/test-migration.json --runtime-role py_interview_app
```

第一条以配置里的 owner 身份执行，把库升到 `054_interview_public_source_provenance.sql`（已是最新时输出 `applied: []`，可安全重跑）。第二条创建或升级 `checkpoint` schema，并把运行角色 `py_interview_app` 加为授权对象（同样可安全重跑）。

#### 旧库报 `42501 permission denied for schema pg_catalog`

这表示 `checkpoint` schema 已存在，但它（或 `memory`）的属主不是配置里的 owner，常见于从旧测试库复制或恢复的数据。先只读核对，不要急着删除：

```sql
SELECT nspname, nspowner::regrole AS owner, nspacl FROM pg_namespace
 WHERE nspname IN ('checkpoint', 'memory') ORDER BY 1;
SELECT has_schema_privilege('py_interview_app', 'checkpoint', 'USAGE') AS checkpoint_usage,
       has_schema_privilege('py_interview_app', 'memory', 'USAGE') AS memory_usage;
```

按结果二选一，两种做法都保留已有 schema 和业务数据：

- **由合法属主补权限**：用 `checkpoint`／`memory` 的实际属主连接（作为 `--owner-config` 的用户）重跑第二条；或由该属主手动执行 `GRANT USAGE ON SCHEMA …` 与各表的 `SELECT, INSERT, UPDATE, DELETE`。
- **迁到按正确配置新建的库**：适用于需要确认记忆能力的场景。在全新库上初始化（迁移 + checkpoint 初始化）是已验证的路径。

注意：只补 `checkpoint` 权限**不能**证明记忆投影可用。`memory` 缺失或不可用时应用会静默降级（只记 `memory.projection_failed`，不向用户报错），需要按上面的第二个查询确认 `memory_usage = true`，并用一条真实记录做读写核对。


## Windows 源码启动

需要 Git、Docker Desktop、PowerShell、Node 24.19 系列和 pnpm 11.25。项目通过脚本安装锁定版本的 Python 和 uv。GitHub 源码快照包含桌面端代码，下面的 Web 入口是最简体验方式。

在仓库根目录运行，Docker Desktop 需已启动。

```powershell
.\scripts\bootstrap-python.ps1
$py = ".\.venv\Scripts\python.exe"
& $py -m interview_agent.storage.provision --root .
& $py -m interview_agent.storage --config .private/postgres/migration.json --root .
& $py -m interview_agent.interview_prep.checkpointer --owner-config .private/postgres/migration.json --runtime-role py_interview_app
& $py -m interview_agent.worker.provision --root .
pnpm --dir apps/web install --frozen-lockfile
```

启动 API 与前端。以下每行分别在仓库根目录的独立终端运行。

```powershell
.\.venv\Scripts\python.exe -m interview_agent.api --config .private/postgres/app.json
pnpm --dir apps/web dev
```

在独立终端启动所需后台 Worker。前两行即可完成核心准备与面试链路，其余三行支持模糊目标协调、材料任务和岗位研究。

```powershell
.\.venv\Scripts\python.exe -m interview_agent.interview_prep.worker --config .private/redis/worker.json --provider scripted
.\.venv\Scripts\python.exe -m interview_agent.interviews.worker --config .private/redis/worker.json --provider scripted
.\.venv\Scripts\python.exe -m interview_agent.career.worker --config .private/redis/worker.json --provider scripted
.\.venv\Scripts\python.exe -m interview_agent.materials.worker --config .private/redis/worker.json --provider scripted
.\.venv\Scripts\python.exe -m interview_agent.career.research_worker --config .private/redis/worker.json --provider scripted
```

访问 [工作台](http://127.0.0.1:5174)，API 的 [健康检查](http://127.0.0.1:3100/health) 和 [OpenAPI](http://127.0.0.1:3100/docs) 可单独打开。容器、配置和数据卷供本机开发，默认监听回环地址。

## 实现结构

| 模块 | 实现 |
| --- | --- |
| Web 与桌面 | React、TypeScript、Vite。Windows 桌面使用 Tauri 与 Python sidecar |
| API 与持久化 | FastAPI、PostgreSQL，SQL 迁移提供账号、场次、材料、项目状态与模型用量 |
| 后台执行 | Redis Streams 与 PostgreSQL 任务记录，使用版本、幂等键和租约控制并发 |
| 准备与面试 | LangGraph／LangChain 编排，后端约束工具、状态与用量。题库、岗位文本和可选公共正文帮助出题 |
| 评测 | 模拟传输、场次回放、按考点覆盖、成对真实评测。评测样例使用合成数据 |

源码入口位于 `backend/src/interview_agent`、`apps/web`、`apps/desktop`。测试、SQL 迁移（当前至 `056_business_profile.sql`，从旧版升级与首次初始化均执行同一 `interview_agent.storage` 迁移命令）、依赖锁文件和内置样例随源码提供。

### 目录结构概览

| 目录 | 说明 |
| --- | --- |
| `backend/` | FastAPI API、PostgreSQL 迁移（`001`–`056`）、Redis Streams Worker、LangGraph 编排与 E1/E2 评测模块（`backend/src/interview_agent/evaluation/`） |
| `apps/web/` | React + TypeScript + Vite H5 三端通用前端（Editorial Pine / 曜石雾松主题）与 Playwright 验收测试 |
| `apps/desktop/` | Windows Tauri 桌面宿主与 sidecar 集成 |
| `benchmarks/` | 离线评测基准集（含 `interview-recall-v0.2` 108 题多岗位语料与 `wiki-replay-holdout-v0.1`） |
| `fixtures/` | 合成测试夹具、题库样例与评估输入（含 `evaluation/real-jobs/sealed/` 留出样本） |
| `scripts/` | 本机环境初始化、桌面构建/打包与联调校验脚本 |
| `docs/` | 路线图（`ROADMAP.md`）与第三方开源许可证声明（`third-party/`） |

## 版本演进

| 版本 / Tag | 节点摘要 |
| --- | --- |
| `v0.6.0` | 初始公开桌面预览版，包含单场模拟面试、简历材料整理、岗位研究、题库与预算账本基础能力 |
| `v0.6.1` | 桌面预览升级：公开面经来源追溯（迁移 `054`）、LangGraph Checkpointer、单 Worker 空闲退避优化与 H5 三端前端改版 |
| `v0.7.0`（当前 `main`） | **多阶段面试主线 + E2（RAG & Wiki）评测加固**：新增一面 → 二面 → 三面 → 综合复盘（迁移 `055`–`056`）、服务端跨面主问去重（`question_already_asked_in_process`）、二面深度场景能力路由、高信号跨轮交接（≤3 条）、8 节点 Wiki 复用漏斗与 S01–S12 安全/撤回竞态回归、冻结题面修复载荷与 32 KiB 上下文裁剪。默认检索策略保持 `R2`（词面+别名+考点准入），外部业务画像保持可关闭实验开关 |

## 验证和后续

```powershell
.\.venv\Scripts\python.exe -m pytest -q backend/tests/test_interview_wiki_contract.py backend/tests/test_oc30r3_browser_assets.py backend/tests/test_interview_experiences.py -m "not postgres and not redis"
node apps/web/tests/browser-lookup.test.cjs
pnpm --dir apps/web typecheck
pnpm --dir apps/web build
```

可选的三组浏览器验收（资料与题库设置页、公开来源与 Wiki、工作台全流程）位于 `apps/web/tests/{oc18-materials-surface,public-sources-panel,workbench-full-flow}.mts`，可通过 `python -m interview_agent.evaluation.browser_session` 在隔离测试库上以 `scripted` 模式运行；需要本机 Chromium 或执行 `pnpm --dir apps/web exec playwright install --only-shell chromium`，默认产物写入已忽略的 `test-results/` 与 `.private/` 目录。

同机单 Worker 短突发基准参考（4C8G 单机回环测试 API、单 Worker、16 场、`scripted` 模型、无外网调用）：采用空闲退避后，提交回答到业务结果可见的 nearest-rank P95 正序由 `23.305 s` 降至 `11.559 s`，倒序由 `23.364 s` 降至 `14.774 s`，重复提交 202／409 业务结果唯一且 5 项实库恢复回归通过。该组数据仅用于同机短突发瓶颈验证，不作为云端真实模型延迟或长期稳态容量承诺。

桌面安装包（`v0.6.1`）为未签名的本地预览，独立于本次源码同步。自动更新、多阶段面试演进、双机压测、生产托管以及跨平台安装各有独立的实现与验收计划。Windows 打包脚本使用开发机工具链路径，可按本机环境调整。[后续路线](docs/ROADMAP.md)

本项目原创部分使用 MIT 许可证。第三方依赖和资料适用各自条款。[许可证](LICENSE) · [第三方声明](docs/third-party/NOTICE.md)
