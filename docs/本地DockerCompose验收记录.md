# 本地 Docker Compose 验收记录

- 日期：2026-12-15（Asia/Shanghai）
- 环境：Windows、Docker Desktop Linux 容器
- 项目名：`payresolve-demo`
- 结论：本地 Compose 栈已实际运行并通过 API 冒烟、pgvector 检索、迁移重入、备份恢复、队列积压 Drill 与重启恢复检查。该结果**只代表本地预演**，不是真实支付渠道、真实云或生产验收。

## 1. 构建与启动

执行：

```powershell
docker build --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple `
  -t payresolve-demo-api:latest backend
docker build -t payresolve-demo-web:local -t payresolve-web:local frontend
docker compose -f docker-compose.yml up -d --no-build
```

- 自定义镜像 `payresolve-postgres:local` 包含 PostgreSQL 15 与官方 pgvector 0.8.0 扩展文件。
- 后端镜像 `payresolve-demo-api:latest` 按 `backend/requirements.lock` 的 70 个精确版本构建成功；镜像内 `pip freeze` 与锁文件逐项一致，`fastapi 0.168.1`、`SQLAlchemy 2.1.10`、`cryptography 47.0.0`、LangGraph 与 psycopg 导入成功，容器以 UID/GID `10001` 运行。证据：`artifacts/compose/image-dependencies.txt`。
- 前端镜像 `payresolve-demo-web` 构建成功；修复了 `.dockerignore` 误排除 `dist` 以及非 root Nginx 重复 `pid` 指令的问题。Nginx 的 `/api/`、`/mcp`、`/health` 均代理到 `payresolve-api:8000`，Compose 为 `api` 服务提供同名网络别名，因此同一配置可用于 Compose 与 Kubernetes。
- Compose 使用非默认端口：API `18000`、Web `18080`、PostgreSQL `15432`、Redis `16379`、MinIO `19000/19001`。

容器状态证据：`artifacts/compose/ps.json`。

## 2. 健康检查与数据链路

- `GET http://127.0.0.1:18000/health` 返回 `status=ok`、`checks.database=ok`、`checks.ledger_balanced=true`。
- `GET http://127.0.0.1:18080/` 返回 HTTP `200`，页面包含 `PayResolve`；经 Web 容器访问 `GET http://127.0.0.1:18080/health` 同样返回 `status=ok`，证明 Nginx 到 API 的实际代理可用。
- 首次 `db-init` 使用 PostgreSQL 完成迁移并写入五条合成场景；重复执行 `db-init` 返回 `ok=true`、`migration_mode=upgraded_to_head`、`seeded=false`。
- PostgreSQL 扩展检查返回 `pgvector=0.8.0`。
- 登录后 `GET /api/policies` 返回 `retrieval_backend=pgvector`、`backend_info.active=pgvector`、`index.chunk_count=17`、`index.synced=true`、`index.content_hash=8979d211230493f7796ca39e4476834737cb2f2f104ad10bf04ee567ed60a577`。首次复验发现“索引内容未变化时”被误报为 `synced=false`；修正后使用 `reindexed` 区分本次是否写入，`synced` 只表示索引与当前知识库一致。
- Worker 日志持续输出 `worker.cycle`，包含 webhook、jobs、outbox、自动回滚与对账周期结果；队列积压 Drill 的 6 个 `drill.queue_probe` 任务全部由 Worker 处理完成。

证据：`artifacts/compose/health-after-rebuild.json`、`pgvector-after-rebuild.json`、`pgvector-version.txt`、`db-init-initial.log`、`db-init-rerun.log`、`jobs.json`、`services-after-rebuild.log`、`web-status.txt`。

## 3. API 冒烟

执行：

```powershell
.\.venv\Scripts\python.exe scripts\smoke_api.py --base-url http://127.0.0.1:18000 --reset-scenario
```

最终结果保存于 `artifacts/compose/smoke.json`：

- `ok=true`、`health=ok`；
- 匿名访问 `/api/cases` 返回 `401`；
- 审计角色启动场景返回 `403`，发布角色批准案例返回 `403`，越权行为进入审计；
- 风控角色完成独立审批后，运营角色执行退款 `12000 USD`；
- 重复执行返回同一退款，未重复出款；
- 退款后账本仍平衡，生成新的平衡凭证；
- 返回 `external_payment_verified=false`、`cloud_deployment=not_verified`。

第一次执行暴露了 `scripts/smoke_api.py` 未初始化 `risk` 客户端的脚本错误；修复并增加仅用于重复验收的 `--reset-scenario` 参数后，上述最终冒烟通过。冒烟脚本还改为从 `/health` 读取并校验 `external_payment_verified=false` 与 `cloud_deployment=not_verified`，不再由脚本自行写入结论。

## 4. 备份、恢复与故障演练

以发布管理员身份实际调用并保存结果：

1. 创建备份：`POST /api/releases/backups`，返回 31 张表、132 行、SHA-256 校验和；证据 `artifacts/compose/backup.json`。
2. 恢复备份：`POST /api/releases/backups/{id}/restore`，返回 `verified=true`、`ledger_balanced=true`、`restored_tables=31`；证据 `artifacts/compose/restore.json`。
3. 数据库恢复演练：`POST /api/releases/drills/database-restore`，返回 `status=completed`、`rows_match_backup=true`、`probe_removed=true`、`ledger_balanced=true`；证据 `artifacts/compose/db-drill.json`。
4. 队列积压演练：`POST /api/releases/drills/queue-backlog`，注入 6 个探针任务，最终剩余 0，全部完成；证据 `artifacts/compose/queue-drill.json`。
5. `docker compose restart api` 后健康检查恢复为 `status=ok`，备份与恢复后数据仍存在；证据 `artifacts/compose/health-after-restart.json`。

## 5. 明确边界

- 支付执行路径为 `Local Simulator`；Stripe、PayPal、Adyen、Airwallex、Checkout.com 的真实 Sandbox 均未验证。
- 未部署真实云，未提供公网地址。
- 备份为本 Demo 的合成业务表 JSON + 校验和恢复，不等同于生产数据库物理备份、跨区域容灾或 KMS 托管。
- 本次验收环境为 Windows 上的 Docker Desktop；Linux CI 与本地 Kubernetes 结果分别在 CI 配置和 Kubernetes 验收记录中说明。
