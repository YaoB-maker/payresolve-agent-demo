# 恪尽职守 · PayResolve 海外订阅支付售后 Agent Demo

这是一个面向海外订阅支付售后场景的本地可运行 Demo：用版本化政策、多 Agent 编排、严格审批和只追加复式账本处理重复扣款、3DS/SCA、拒付、订阅税费、支付编排、结算与对账。

所有客户、订单、支付、拒付、账单、结算与邮件数据均为合成数据。除可选的 Agnes 模型 API 和本地 MCP 协议外，Demo 不调用真实支付、税务、拒付、邮件或资金服务。

## 真实性与交付边界

- `Demo Script`：离线确定性模型模式，用于重复演示与自动化测试。
- `Agnes`：真实模型 `agnes-3.0-flash`，通过本机密钥文件或环境变量启用；密钥不写入项目、数据库、日志或报告。
- `Local Simulator`：当前唯一的业务支付执行路径。
- 五家支付平台适配器（Stripe、PayPal、Adyen、Airwallex、Checkout.com）已完成统一契约、能力矩阵、本地模拟器和契约测试；**真实 Sandbox 因凭据缺失未验证**。
- 云部署仅有模板和静态校验，**未在真实云验证**，也没有公网地址。
- 本地 Kubernetes 已完成清单、脚本与 Kustomize 静态检查，但节点镜像不可得导致 Kind 集群未创建，实际部署与回滚未验证，详见[本地 Kubernetes 验收记录](docs/本地Kubernetes验收记录.md)。
- 浏览器最终验收 15/15 通过，使用本地前后端与 `SYNTHETIC` 数据，详见[浏览器验收记录](docs/浏览器验收记录.md)。
- 本项目不构成 PCI DSS 认证，不采集或存储 PAN、CVV、验证码或 3DS 密码。

## 快速启动

### Windows 本地开发

要求 Python 3.10+、Node.js 20+。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.lock
Push-Location frontend
npm ci
Pop-Location

$env:PYTHONPATH = "backend"
$env:DATABASE_URL = "sqlite:///./data/payresolve.db"
.\.venv\Scripts\python.exe -m app.db_init
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

另开一个终端启动前端：

```powershell
Set-Location frontend
npm run dev
```

访问 `http://127.0.0.1:5173`。演示账号密码均为 `demo123`：

| 角色 | 账号 |
| --- | --- |
| 运营专员 | `operator@payresolve.local` |
| 风控/财务 | `risk@payresolve.local` |
| 发布管理员 | `release@payresolve.local` |
| 审计查看者 | `audit@payresolve.local` |

API 健康检查：`http://127.0.0.1:8000/health`；OpenAPI：`http://127.0.0.1:8000/docs`。

### Docker Compose

Compose 使用 PostgreSQL + pgvector、Redis、MinIO、API、Worker 与 Nginx 前端，隔离项目名为 `payresolve-demo`：

```powershell
Push-Location frontend
npm ci
npm run build
Pop-Location

docker compose -f docker-compose.yml up -d --build
.\.venv\Scripts\python.exe scripts\smoke_api.py --base-url http://127.0.0.1:18000 --reset-scenario
```

端口：API `18000`、Web `18080`、PostgreSQL `15432`、Redis `16379`、MinIO `19000/19001`。

只停止本项目栈：

```powershell
docker compose -f docker-compose.yml down
```

## 可选真实模型

不要把密钥文件复制到项目目录。仅在运行环境指定本机文件路径：

```powershell
$env:DEMO_MODEL = "agnes"
$env:ENABLE_REAL_MODEL = "true"
$env:AGNES_KEY_FILE = "C:\Users\Windows\Desktop\key.md"
```

运行完整 100 条真实模型评测并保存不含密钥的结构化报告：

```powershell
.\.venv\Scripts\python.exe scripts\run_real_agnes_eval.py `
  --key-file $env:AGNES_KEY_FILE `
  --output artifacts\evaluation\real_agnes_latest.json
```

## 演示入口

1. **总览与场景**：五条合成场景、主故事入口、服务/模型/渠道/发布状态。
2. **案例工作台**：客户对话、证据、政策引用、多 Agent 执行计划、审批、故障注入与恢复。
3. **支付与财务**：订阅、税费、3DS、支付编排、拒付、五家渠道、账本、多币种结算与对账。
4. **评测与治理**：100 条黄金集、Prompt 对比、政策生命周期与优化闭环。
5. **追踪与告警**：多 Agent 父子 Span、工具/MCP 调用、根因分类、告警确认。
6. **发布与运维**：Feature Flag、金丝雀、回滚、健康状态、备份恢复与故障演练。

完整操作步骤见 [演示脚本](docs/演示脚本.md)。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest backend\tests -q
Push-Location frontend
npm audit --omit=dev --audit-level=high --registry=https://registry.npmjs.org
npm run typecheck
npm run build
npx playwright test
Pop-Location

.\.venv\Scripts\python.exe scripts\secret_scan.py
docker compose -f docker-compose.yml config --quiet
kubectl kustomize deploy\k8s | Out-Null
.\scripts\ci_local.ps1
```

实际通过项、失败项与外部边界记录在：

- [TODO.md](TODO.md)
- [需求追踪矩阵](docs/需求追踪矩阵.md)
- [已知限制](docs/已知限制.md)
- [本地 Docker Compose 验收记录](docs/本地DockerCompose验收记录.md)
- [浏览器验收记录](docs/浏览器验收记录.md)
- [真实模型评测报告](docs/真实模型评测报告.md)
- [本地 Kubernetes 验收记录](docs/本地Kubernetes验收记录.md)

## 文档导航

- [需求规格说明书](docs/需求规格说明书.md)
- [需求核对清单](docs/需求核对清单.md)
- [技术方案](docs/技术方案.md)
- [API 与 MCP 契约](docs/API与MCP契约.md)
- [OpenAPI JSON](docs/openapi.json)
- [安全与支付数据边界](docs/安全与支付数据边界.md)
- 应用内运行手册：启动后访问 `/runbook`，含 14 个处置章节与 SEV-1..4 分级
- [英文运行手册](docs/RUNBOOK.en.md)
- [英文 README](README.en.md)
- [架构决策记录](docs/ADR/README.md)

所有可公开运行结果均为本地合成数据预演；真实渠道、真实云和生产验收必须另行提供凭据与环境并单独记录。
