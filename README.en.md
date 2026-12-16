# PayResolve Agent Demo

PayResolve is a locally runnable payment-after-sales agent operations console for an overseas SaaS subscription scenario. It demonstrates deterministic refund controls, approval gates, double-entry accounting, channel adapters, webhook recovery, reconciliation, disputes, 3DS/SCA, a versioned policy knowledge base, local MCP, 100-case evaluation, observability, and local release/rollback drills.

All customers, orders, payments, disputes, settlement records, and emails are **synthetic**. Except for the optional Agnes model API and the local MCP protocol, the demo does not call real payment, tax, dispute, email, or funds services.

## Scope and truth labels

- `Demo Script`: deterministic offline model mode used for repeatable local demos and tests.
- `Agnes`: `agnes-3.0-flash` through native Function Calling/Tool Use when a local key is explicitly configured.
- `Local Simulator`: only payment execution path used by business flows.
- Five named provider adapters (Stripe, PayPal, Adyen, Airwallex, Checkout.com) are implemented as contracts/capability matrices; **real Sandbox verification is unverified because test credentials are unavailable**.
- Cloud deployment is a template only and is **not verified on a real cloud**.
- Local Kubernetes manifests and scripts passed static checks, but the Kind cluster was not created because the node image could not be obtained; runtime deployment and rollback remain unverified. See [the local Kubernetes acceptance record](docs/本地Kubernetes验收记录.md).
- The final browser suite passed 15/15 against the local stack with `SYNTHETIC` data; see [the browser acceptance record](docs/浏览器验收记录.md).

## Quick start (Windows development)

Prerequisites: Python 3.10+, Node.js 20+, and optionally Docker Desktop.

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend\requirements.lock
Push-Location frontend
npm ci
npm run build
Pop-Location

$env:PYTHONPATH = "backend"
.venv\Scripts\python.exe -m app.db_init
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In a second terminal:

```powershell
Set-Location frontend
npm run dev
```

Open `http://127.0.0.1:5173`. Demo accounts use password `demo123`:

- `operator@payresolve.local`
- `risk@payresolve.local`
- `release@payresolve.local`
- `audit@payresolve.local`

API health: `http://127.0.0.1:8000/health`. OpenAPI: `http://127.0.0.1:8000/docs`.

## Docker Compose

Build the frontend and start the isolated local stack:

```powershell
Set-Location frontend
npm ci
npm run build
Set-Location ..
docker compose -f docker-compose.yml up -d --build
.venv\Scripts\python.exe scripts\smoke_api.py --base-url http://127.0.0.1:18000
```

The stack uses project name `payresolve-demo` and non-default host ports: API `18000`, web `18080`, PostgreSQL `15432`, Redis `16379`, MinIO `19000/19001`.

Stop only this stack:

```powershell
docker compose -f docker-compose.yml down
```

## Optional real Agnes mode

Never commit a key. Set either `AGNES_API_KEY` or a local key file path:

```powershell
$env:DEMO_MODEL = "agnes"
$env:ENABLE_REAL_MODEL = "true"
$env:AGNES_KEY_FILE = "C:\path\to\key.md"
```

Key resolution, redaction, timeout, schema validation, retries, and cost-basis reporting are described in [docs/ADR/004-model-gateway.md](docs/ADR/004-model-gateway.md).

## Verification

Recommended checks:

```powershell
.venv\Scripts\python.exe -m pytest backend\tests -q
Set-Location frontend
npm run typecheck
npm run build
npx playwright test
Set-Location ..
kubectl kustomize deploy\k8s | Out-Null
docker compose -f docker-compose.yml config --quiet
```

See [TODO.md](TODO.md), [docs/需求追踪矩阵.md](docs/需求追踪矩阵.md), and [docs/已知限制.md](docs/已知限制.md) for verified, simulated, and unverified evidence.

## Operations

For deployment, backup/restore, queue recovery, release/rollback, MCP troubleshooting, and incident response, see [docs/RUNBOOK.en.md](docs/RUNBOOK.en.md). The Chinese requirements and design documents remain authoritative for scope:

- [Requirements specification](docs/需求规格说明书.md)
- [Requirement confirmation checklist](docs/需求核对清单.md)
- [Technical design](docs/技术方案.md)
- [Security and payment data boundaries](docs/安全与支付数据边界.md)
