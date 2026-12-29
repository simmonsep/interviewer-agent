# 生产容器化部署（一页指南）

> 只在用户自己的机器或服务器上部署。默认 `scripted` 模式不调用付费模型；切到 `live` 前必须先有书面批准单与本机授权。

## 拓扑

```
浏览器 ──> proxy (nginx:80, 宿主机 ${HTTP_PORT})
              │
              ▼
           api (127.0.0.1:${API_PORT} → 3100) ── 静态前端 /app/web-dist
              │
   ┌──────────┼───────────────┐
   ▼          ▼               ▼
worker-prep worker-interview  worker-career / materials / research（profile: full）
   │          │               │
   └──────────┴───────┬───────┘
                      ▼
        postgres (无对外端口)   redis (无对外端口)
                      ▲
                    migrate（一次性：SQL 迁移 + checkpointer 初始化）
```

镜像只有一个：`Dockerfile` 的第二阶段同时包含 API、Worker 与迁移入口，靠覆盖 `command` 切换。

## 首次启动

1. 准备环境文件与运行时配置（`deploy/runtime/` 只读挂载到容器 `/app/config/`）：

   ```bash
   cp deploy/.env.prod.example deploy/.env.prod        # 填入数据库/Redis 口令
   mkdir -p deploy/runtime
   cp .private/postgres/test-migration.json deploy/runtime/migrate.json
   cp .private/postgres/app.json           deploy/runtime/api.json
   cp .private/redis/worker.json           deploy/runtime/worker.json
   ```

   `api.json` / `worker.json` 指向 compose 网络内的主机名 `postgres` 与 `redis`，端口用容器内默认的 5432 / 6379。

2. 校验并启动：

   ```bash
   docker compose -f docker-compose.prod.yml --env-file deploy/.env.prod config --quiet
   docker compose -f docker-compose.prod.yml --env-file deploy/.env.prod up -d --build
   docker compose -f docker-compose.prod.yml --env-file deploy/.env.prod ps
   curl -fsS http://127.0.0.1:${HTTP_PORT:-8080}/health
   ```

3. 需要全部 Worker 时加 `--profile full`。

## 升级

```bash
git checkout <new-tag>
docker compose -f docker-compose.prod.yml --env-file deploy/.env.prod build
docker compose -f docker-compose.prod.yml --env-file deploy/.env.prod up -d
```

`migrate` 服务每次都会重跑：迁移按校验和幂等，checkpointer 初始化也是幂等。

## 备份与回滚

- 备份：`docker compose -f docker-compose.prod.yml exec postgres pg_dump -U $POSTGRES_USER $POSTGRES_DB > backup.sql`
- Redis 是队列缓存，不是事实来源；`redis-data` 卷只做快速恢复。
- 回滚：把 `APP_VERSION` 改回上一个标签并 `up -d`；若新迁移已应用，先用 `backup.sql` 恢复到新库再切回旧镜像（项目不提供 down 迁移）。

## 安全检查清单

- [ ] `deploy/.env.prod` 不入库（`.gitignore` 已含 `.env.*`）；口令由你自定，长度 ≥ 32。
- [ ] `postgres` / `redis` 没有任何 `ports` 声明，只通过 compose 网络访问。
- [ ] `api` 只绑 `127.0.0.1`；对外只有 nginx。
- [ ] `deploy/runtime/*.json` 里只有本机角色口令，没有公网地址；`INTERVIEW_AGENT_OTLP_ENDPOINT` 只填回环或 https。
- [ ] 首次运行后 `docker compose logs migrate` 显示迁移已应用且 checkpointer `schema_usage: true`。

## 反向代理二选一：Nginx 或 Caddy

- **Nginx**（`deploy/nginx.conf.example`）：手动管理证书；文件里已含 `limit_req_zone auth_zone/api_zone` 与 `limit_req_status 429`，与应用内限流形成两层。
- **Caddy**（`deploy/Caddyfile.example`）：自动申请和续期 Let's Encrypt 证书，`flush_interval -1` 保证 SSE 不被缓冲，安全头与 5 MB 请求体上限与 Nginx 样例一致。两者只选其一。

## 限流（网关 + 应用双层）

- 应用层（FastAPI）：环境变量 `INTERVIEW_AGENT_RATE_LIMIT_ENABLED=1` 开启；`/health` 永久豁免；三档默认值：`auth` 20 次/60 秒、`expensive`（所有非 GET 写操作）30 次/60 秒、`default` 120 次/60 秒。超限返回 429、`Retry-After` 与 `X-RateLimit-Limit/Remaining/Reset` 头。
- 网关层（Nginx）：`auth_zone` 10 次/分、`api_zone` 120 次/分，超限同样 429。
- 默认关闭应用层限流，离线测试与浏览器回归不受影响。

## 镜像自动构建与发布

`.github/workflows/docker-publish.yml`：推送 `v*` 标签或手动触发；权限仅 `contents: read` + `packages: write`；用 buildx + metadata + build-push 推送到 `ghcr.io/<owner>/<repo>`。SSH 滚动部署是可选的注释块，全部取值来自仓库 secrets，文件里没有真实 IP 或密钥。

## 与 OTLP 观测栈联用

```bash
docker compose -f docker-compose.observability.yml up -d   # 本机 Jaeger（1A 交付）
# deploy/.env.prod 中：
INTERVIEW_AGENT_OTLP_ENDPOINT=http://127.0.0.1:4318
```

JSONL Trace 始终写在本地（`.private/agentops` 或 `INTERVIEW_AGENTOPS_DIR`），OTLP 只是可选外发；端点只接受 https 或回环 http。
