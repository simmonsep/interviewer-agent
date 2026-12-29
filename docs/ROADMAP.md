# 后续开发路线（Roadmap）

截至 **`v1.0.0`**，Interview Workbench 已完成从单场/多阶段面试主线、Editorial Pine / Warm Obsidian 双主题前端、面试 Wiki 8 节点复用、BossHunter 本地连接器、面栈出题画像（Beta）、`general` 通用自建角色、本地 Ollama 免 Key 与个人预算解耦，到 **Agent 全链路可观测性瀑布流与 Prompt 版本注册、统一 Eval Harness 与 PR CI 防回退门禁、多模型容错与 20 项混沌套件、生产容器化部署配置、目标归档与一键脱敏备份恢复** 的完整闭环。

后续演进继续坚持**“先离线门禁、再受控实模、最后人工盲评”**的原则：

| 阶段 | 方向 | 目标与判据 |
| --- | --- | --- |
| **v1.0.1** | 线上防刷限流与 CI/CD 自动交付 | 补齐 FastAPI Redis 滑动窗口限流 + Nginx `limit_req` 防刷、GitHub Actions Docker 镜像自动构建推 GHCR（`docker-publish.yml`）与 Caddy 自动 HTTPS 模板。 |
| **v1.0.x** | Windows 桌面安装包同步至 `v1.0` | 将 Windows Tauri 桌面安装包从 `v0.9.0` 同步打包至 `v1.0.x` 主线，并完成 BossHunter 本机真机字段核对。 |
| **v1.1** | 外部只读通知与可选本地语义增强 | 可选接入 EventFlow / 飞书只读提醒 Webhook（默认关闭、严格脱敏）；按需开放 E2-A 已验证的 INT8 `multilingual-e5-small` 作为设置页可选下载增强包。 |
| **v1.1+** | 大样本评测升级（按需） | 视真实反馈与数据积累决定是否重启：面栈节点 5（20–30 场真实面经留出盲评）、E2-A1 双人盲标题集（κ ≥ 0.70）、GEPA 语义 Judge 校准。 |
| **远期** | 双机私网压测与多实例扩展 | 在现有同机回环基线之外按需开展私网双机压测与多 Worker 水平扩档验证。 |
