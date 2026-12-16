# PayResolve API 与 MCP 契约

本文件说明运行中的 REST API、角色边界和本地 MCP 协议。字段级定义以
[`docs/openapi.json`](openapi.json) 和运行时 `/openapi.json` 为准。数据均为合成数据；
除非显式配置真实 Agnes 模型，否则不调用真实支付、税务、邮件或资金服务。

## 1. 认证与角色

- 登录：`POST /api/auth/login`，使用 JSON `{"email": "...", "password": "..."}`，服务端签发 `HttpOnly` 会话 Cookie。
- 账号：`operator@payresolve.local`、`risk@payresolve.local`、`release@payresolve.local`、`audit@payresolve.local`；演示密码 `demo123`。
- 读取接口：任一已登录角色可访问；写接口按服务端依赖校验角色，越权请求返回 `403` 并写审计。

| 依赖 | 允许角色 | 典型用途 |
| --- | --- | --- |
| `CaseActor` | operator、risk | 案例对话、运行、批准/拒绝、执行、恢复 |
| `ScenarioActor` | operator、risk、release | 启动和重置合成场景 |
| `FinanceActor` | operator、risk | 支付、订阅、税费、拒付、结算、对账写操作 |
| `RiskActor` | risk | 风险、双人复核和拒付确认相关写操作 |
| `ReleaseActor` | release | Feature Flag、金丝雀、回滚、备份、故障演练、故障注入 |
| `OperationsActor` | operator、risk、release | Prompt/政策/版本治理、评测、记忆、告警确认 |
| `AuthUser` | 四类已登录角色 | 只读页面接口 |

## 2. REST 资源组

完整路径、请求体和响应 Schema 见 [`openapi.json`](openapi.json) 与运行中的
`http://127.0.0.1:8000/docs`。当前共渲染 135 条路径。

| 资源组 | 主要端点 | 说明 |
| --- | --- | --- |
| 健康与认证 | `GET /health`、`POST /api/auth/login`、`POST /api/auth/logout`、`GET /api/auth/me` | 本地会话与健康状态；`/health` 明确返回 `external_payment_verified=false`、`cloud_deployment=not_verified` |
| 总览与场景 | `GET /api/overview`、`GET /api/scenarios`、`POST /api/scenarios/{key}/start`、`POST /api/scenarios/{key}/reset` | 五条可运行合成场景；重置保留只追加账本并切换数据集版本 |
| 案例与审批 | `GET /api/cases`、`GET /api/cases/{id}`、`POST /api/cases/{id}/messages`、`run`、`cancel`、`approve`、`reject`、`return`、`execute`、`resume` | 审批绑定计划哈希与版本；重复执行幂等；`run` 可带 `max_duration_ms`，`cancel` 或超时只降级转人工且不产生退款；故障和恢复进入时间线与审计 |
| 记忆 | `GET/POST/DELETE /api/memories/{customer_id}`、`POST /api/memories/{customer_id}/reset` | 仅保存明确确认的非敏感偏好，按客户隔离 |
| 财务与支付 | `/api/payments`、`/api/refunds`、`/api/ledger`、`/api/subscriptions`、`/api/taxes`、`/api/orchestrations`、`/api/acquisitions`、`/api/settlements` | 支付、退款、复式账本、订阅、税费、编排、跨境收单和多币种结算；执行路径为 Local Simulator |
| 渠道与 Webhook | `/api/providers`、`/api/webhooks/{provider}`、`/api/webhook-events` | 五家适配器/能力矩阵和 HMAC 验签、去重、乱序保护与持久化队列 |
| 3DS、拒付与风险 | `/api/three-ds/*`、`/api/disputes/*`、`/api/risk/*`、`/api/cases/{id}/handoff` | SCA 状态流、模拟拒付生命周期、风险信号和跨角色协作 |
| 对账与结算 | `/api/reconciliation/*`、`/api/settlements/import` | 精确最小货币单位匹配、差异单、重新匹配、人工确认和补偿任务 |
| Agent 与政策 | `/api/agent/run`、`/api/agent/traces`、`/api/policies`、`/api/policies/drafts`、`/review`、`/publish`、`/reindex`、`/{doc_id}/rollback` | 多 Agent、政策生命周期、混合检索引用和索引版本 |
| 版本与评测 | `/api/versions`、`/api/version-experiments`、`/api/prompts`、`/api/prompt-optimizations`、`/api/evaluations`、`/api/evaluations/latest?dataset_size=100`、`/api/evaluations/run` | 五类版本注册表、实验分流、Prompt 回归和失败样本优化闭环；`dataset_size` 可选，用于区分黄金集与小样本调试记录 |
| 追踪与告警 | `/api/agent/traces/{id}`、`/api/agent/alerts`、`/api/alerts`、`/api/runbook`、`/api/mcp/audit` | 父子 Span、成本延迟、根因分类、告警确认、告警到运行手册深链和 MCP 审计；`/api/runbook` 返回 14 个处置章节、SEV-1..4 分级与复盘模板 |
| 发布与运维 | `/api/releases/*`、`/api/feature-flags/*`、`/api/releases/backups`、`/api/releases/drills/*`、`/api/jobs`、`/api/outbox` | 本地金丝雀、自动/人工回滚、备份恢复、队列积压演练与运维台 |

## 3. 关键错误与幂等约定

- 参数错误返回 `4xx` 和结构化 `detail`；未认证返回 `401`；角色或资源越权返回 `403` 并写 `rbac.denied` 审计。
- 支付和退款写操作使用持久化唯一幂等键；相同键相同请求返回原结果，相同键不同参数拒绝。
- 渠道结果未知时返回 `requires_action`/`unknown` 语义，不允许生成新的退款键；必须查询或人工核查。
- 对账差异处理只生成差异单与补偿任务，不直接篡改历史账本。
- 生产提升或自动回滚门禁失败返回 `release_gate_failed`；被拦截的发布保留审计与告警。
- MCP 认证失败返回 JSON-RPC `-32001` 和 HTTP `401`；权限失败返回 `-32003`；非法参数返回 `-32602`。

## 4. 本地 MCP

- 端点：`POST /mcp`，JSON-RPC 2.0，单请求对象（不接收批量数组）。
- 协议版本：`2025-06-18`，兼容 `2025-03-26`、`2024-11-05`。
- 鉴权：`Authorization: Bearer <token>` 或 `X-MCP-Token`。本地默认令牌由 `MCP_LOCAL_TOKEN` 配置；可通过 `MCP_LOCAL_TOKENS_JSON` 为不同主体配置角色和案例范围。
- 支持方法：`initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`。
- 只读工具（当前 8 个）：`calculate_proration`、`calculate_tax`、`check_channel_health`、`get_case_snapshot`、`query_payment_outcome`、`reconciliation_preview`、`risk_preview`、`search_policy`。
- 数据边界：工具继承令牌角色、`case_id`/`X-MCP-Case-Id` 范围、脱敏和审批规则；资金写工具不接受 MCP 调用，不能绕过人工审批。
- 故障语义：鉴权失败、非法参数、超时、断连和重复委派记录到 `/api/mcp/audit` 与 Trace/告警，并降级到本地工具或人工处理。

## 5. OpenAPI 复现

在仓库根目录执行：

```powershell
.\.venv\Scripts\python.exe -c "import sys,json,pathlib; sys.path.insert(0,'backend'); from app.main import app; pathlib.Path('docs/openapi.json').write_text(json.dumps(app.openapi(), ensure_ascii=False), encoding='utf-8')"
```

运行时可直接访问 `http://127.0.0.1:8000/openapi.json`；本地 Compose 使用
`http://127.0.0.1:18000/openapi.json`。
