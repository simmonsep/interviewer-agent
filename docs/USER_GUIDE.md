# 用户使用指南（User Guide）

本指南面向首次使用 **Interview Workbench（求职面试工作台）** 的个人用户，涵盖 2 命令快速启动、本地 Ollama / 公网模型配置、自建任意岗位与自定义概念表、简历导入与 BossHunter 本机同步。

---

## 1. 两步启动本地工作台（Windows / macOS / Linux）

前置条件：已安装 Docker、Python（见 `.python-version`）与 Node 24 / pnpm 11。

### 第一步：拉起本地基础设施与初始化（仅首次）

```bash
# 1. 拉起本地开发用 PostgreSQL + Redis（支持通过环境变量覆盖端口）
docker compose up -d

# 2. 初始化 Python 虚拟环境、数据库迁移（001–059）与前端依赖
# Windows PowerShell 可用 .\scripts\bootstrap-python.ps1；macOS / Linux 可直接 uv sync / pip install -e .
python -m interview_agent.storage.provision --root .
python -m interview_agent.storage --config .private/postgres/migration.json --root .
python -m interview_agent.interview_prep.checkpointer --owner-config .private/postgres/migration.json --runtime-role py_interview_app
python -m interview_agent.worker.provision --root .
pnpm --dir apps/web install --frozen-lockfile
```

### 第二步：一条命令启动全部服务

```bash
# 默认免费 scripted 演练模式（不消耗任何 API 费用）
python scripts/dev-up.py

# 接入真实模型（先在设置页配好模型或本地 Ollama）
python scripts/dev-up.py --provider live

# 如需同时启动模糊目标协调、材料整理与岗位研究 Worker：
python scripts/dev-up.py --provider live --all-workers
```

启动后浏览器访问 `http://127.0.0.1:5174`；按 `Ctrl+C` 会自动清理全部子进程。

---

## 2. 配置大模型（公网 API 或本地 Ollama）

打开左侧 **设置 → 模型**：

- **快捷预设**：一键填入 **DeepSeek**、**OpenAI**、**OpenRouter** 或 **本地 Ollama** 的常用 `base_url` 与默认 `model`（点击预设不会清空已输入的 API Key，也不会自动保存或联网）。
- **本地 Ollama 免 Key 运行**：
  - 仅本机回环地址（`http://127.0.0.1:...` / `http://localhost:...` / `http://[::1]:...`）允许使用 `http://` 并留空 API Key；公网端点强制 `https://` 且必须提供有效 Key，严防 SSRF 与明文泄漏。
  - 本地模型推理较慢时，可将 **请求超时（秒）** 调大（支持 `15–300` 秒，建议本地模型设为 `120` 秒）。
- **个人费用保护上限**：可按需调整个人费用保护上限（`0.2–50` 元）与各模块授权上限，系统继续通过 `BudgetedTransport` 与 `KNOWN`/`UNKNOWN` 账本防止失控扣费。

> 当后端以 `--provider scripted` 运行时，顶栏会显示 **「演练模式 · 未接大模型」** 徽章，点击即可直达模型设置页。

---

## 3. 自建任意岗位与自定义概念表（`general` 角色）

系统内置 `java-backend`、`ai-application` 与 **`general`（通用 / 自建岗位）** 三种角色：

- 如果你应聘**前端、Go、C++、算法、数据分析、嵌入式或产品**等非内置方向，直接选择 **`通用 / 自建岗位（general）`**。
- `general` 角色绝不混入 Java/Redis/Agent 专属题，而是优先依据你的 **JD 原文、简历项目经历、私有题库与已发布面试 Wiki** 出题；兜底仅使用通用工程与方法论题包。

### 扩展自定义岗位概念表（`INTERVIEW_AGENT_CONCEPTS_PATH`）

系统默认从 `backend/src/interview_agent/question_banks/concepts.json` 加载考点概念映射，用于把 JD 要求与私有题库/Wiki 跨中英文同义词关联起来。你可以通过环境变量叠加自定义概念文件：

```json
{
  "frontend-state": [
    "\\b(?:react|vue|redux|zustand|pinia)\\b|状态管理",
    "\\b(?:re-?render|memo|fiber|reactivity)\\b|响应式|重渲染|性能优化"
  ],
  "data-ab-testing": [
    "\\b(?:a/b\\s*test\\w*|experimentation)\\b|AB实验|对照实验",
    "\\b(?:p-?value|significance|sample\\s*size|cuped)\\b|显著性|样本量|分流"
  ]
}
```

设置环境变量后启动即可生效（非法 JSON 或无效正则会自动安全跳过，不会影响主链路）：

```bash
# macOS / Linux
export INTERVIEW_AGENT_CONCEPTS_PATH=/path/to/my-concepts.json

# Windows PowerShell
$env:INTERVIEW_AGENT_CONCEPTS_PATH = "C:\path\to\my-concepts.json"
```

---

## 4. 简历上传与复盘导出

- **支持的简历格式**：直接上传 **PDF（纯文本，≤10 页）**、**DOCX**、**Markdown（`.md`）** 与 **纯文本（`.txt`）**，单文件上限 2 MiB / 20,000 字符。
  - 若使用 Canva / 超级简历导出的**图片型/扫描版 PDF**，会提示无法提取文字；请重新导出文字版 PDF、改传 `.docx`/`.md`/`.txt`，或直接复制正文粘贴。
- **复盘一键导出 Markdown**：在单场复盘页与多阶段综合复盘区右上角，点击 **「导出 Markdown」** 或 **「复制 Markdown」**，即可零费用将真实复盘记录带走存入 Obsidian / Notion / 飞书笔记。

---

## 5. 可选：连接本机 BossHunter（只读回环）

如果你本机运行了开源项目 BossHunter（默认监听 `http://127.0.0.1:8686`）：

1. 在 **设置 → 连接器** 中手动开启 **BossHunter 本地连接器**（默认关闭，仅允许 `127.0.0.1` / `localhost` 只读 GET，绝不自动投递或代聊）；
2. 前往 **岗位研究** 页面点击同步，即可将本机已检索岗位导入为本地快照并直接用于多阶段模拟面试。

---

## 6. 常见问题（FAQ）

- **Q：为什么首次启动后面试官回复是固定的？**
  - A：默认使用免费的 `--provider scripted` 演练模式以防误扣费。在设置页填好模型或本机 Ollama 后，用 `python scripts/dev-up.py --provider live` 启动即可。
- **Q：旧库升级后报 `42501 permission denied for schema pg_catalog`？**
  - A：请参考 `README.md` 顶部折叠区「首次初始化、从旧版本升级数据库及 42501 权限排障」重新授予 `checkpoint` / `memory` schema 权限。
- **Q：从 `v0.8.0` 升级到 `v0.9.0` 需要做什么？**
  - A：在源码根目录重新执行一次幂等迁移命令 `python -m interview_agent.storage --config .private/postgres/migration.json --root .`（将应用 `058_general_role.sql` 与 `059_personal_model_budget.sql`）。
