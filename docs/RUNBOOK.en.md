# PayResolve Operations Runbook

This runbook covers the local demo only. It does not authorize real payment traffic, production customer data, public exposure, or cloud deployment.

## 0. Local prerequisites and install

Use the locked backend dependency set:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend\requirements.lock
npm --prefix frontend ci
```

The root [README](../README.md) lists the full local startup steps. The locked file is also the source of truth for Docker and CI installs.

## 1. Service health

Check the API:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
```

Expected fields:

- `status: ok`
- `ok: true`
- `data: SYNTHETIC`
- `checks.ledger_balanced: true`
- `external_payment_verified: false`
- `cloud_deployment: not_verified`

If the ledger is not balanced or `/health` returns `503`, stop demos and capture `/api/ledger`, recent audit events, and worker logs. Do not edit ledger rows to force recovery.

## 2. Database initialization and reset

Initialize an empty database:

```powershell
$env:PYTHONPATH = "backend"
.venv\Scripts\python.exe -m app.db_init
```

Reset all synthetic data from an authorized operator, risk/finance, or release account:

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/admin/reset `
  -ContentType "application/json" -Headers $headers -Body '{"confirm":true}'
```

The reset rebuilds the schema, reseeds five scenarios, users, flags, releases, alerts, reconciliation, and resets the agent state store. Back up anything needed for evidence first.

## 3. Durable worker and queue

Run one cycle:

```powershell
$env:PYTHONPATH = "backend"
.venv\Scripts\python.exe -m app.worker --once
```

Run continuously:

```powershell
.venv\Scripts\python.exe -m app.worker --poll-seconds 2
```

The durable source of truth is the database job/outbox table. A worker cycle processes pending webhooks, due dunning/compensation jobs, outbox events, and daily reconciliation.

If jobs accumulate:

1. Inspect `/api/jobs`, `/api/outbox`, and `/api/webhook-events`.
2. Confirm workers are running and can reach the database.
3. Run a single cycle and inspect `attempts`, `last_error`, and `status`.
4. Use the operations drill to create/resolve a controlled queue backlog and record the audit evidence.
5. Do not requeue a refund/financial side effect with a new idempotency key.

## 4. Backup, restore, and drills

Create a backup as release admin:

```powershell
POST /api/releases/backups
```

Restore only during a planned local drill:

```powershell
POST /api/releases/backups/{backup_id}/restore
```

The restore validates the schema shape and SHA-256 checksum. A tampered backup is rejected. Re-run health and compare row counts plus ledger balance.

Run controlled drills:

- `POST /api/releases/drills/database-restore`
- `POST /api/releases/drills/queue-backlog`

Backups contain synthetic business tables and PBKDF2 password hashes, but no model key, session secret, or webhook secret. Keep `backend/data/backups/` local and delete obsolete drill files after evidence capture.

## 5. Payment timeout and webhook loss

### Failure type: API response timeout / outcome unknown

1. Refund state must be `unknown` and case state `QUERYING_OUTCOME`.
2. Query the provider result using the existing idempotency key or provider transaction ID.
3. Never submit a new refund with a new idempotency key.
4. Resolve only after query/reconciliation confirmation; verify one refund and a balanced ledger.

### Failure type: webhook delayed, lost, duplicated, or out of order

1. Verify HMAC signature and timestamp window.
2. Persist the webhook first; process asynchronously or via worker catch-up.
3. Deduplicate by provider + event ID.
4. A stale processing event must not regress a succeeded state; conflicting amounts enter manual review.
5. If the webhook is lost, query the channel or reconcile instead of resending a new refund.

## 6. Reconciliation differences

- Matching tolerance is exactly `0` minor units.
- Running reconciliation never updates the ledger or refund state.
- Differences create issues with type, internal/provider amounts, currency, fee/FX evidence, and audit history.
- An authorized user can add a note, rematch, close with a reason, or confirm a compensating task.
- Confirm ledger balance and new compensation entries after resolution.

## 7. Release, canary, and rollback

### Application-level release control

- Only release admins can modify flags, start canary, promote, or roll back.
- Canary records traffic percentage, version, metrics, gate decision, and rollback reason.
- Fund-safety violations, error rate, tool failures, latency, or task success degradation must block promotion and can force rollback.

### Local Kubernetes

Apply the local namespace and workload manifests, then generate the local TLS and runtime secrets:

```powershell
kubectl apply -k deploy\k8s
.venv\Scripts\python.exe scripts\create_k8s_tls_secret.py
kubectl -n payresolve wait --for=condition=available deployment/payresolve-api --timeout=180s
kubectl -n payresolve wait --for=condition=available deployment/payresolve-web --timeout=180s
```

`scripts\create_k8s_tls_secret.py` creates `payresolve-tls` and `payresolve-secrets` in the `payresolve` namespace. Static Kustomize rendering is not runtime evidence; record actual cluster, rollout, and rollback results separately.

Port-forward for local smoke:

```powershell
kubectl -n payresolve port-forward svc/payresolve-api 18000:8000
```

For a local image rollout, update the API Deployment image, wait for rollout, run `scripts/smoke_api.py`, and call `kubectl rollout undo` if the gate fails. Record whether a real cluster was available. Static manifest validation is not deployment evidence.

## 8. MCP authentication failure or disconnect

1. Inspect `/api/mcp/audit` and `/api/alerts?type=mcp_auth_failure`.
2. Check the local token, role, and case scope.
3. Do not bypass approval or widen scope to “make it work”.
4. Use the tool fallback or human review after logged authentication failure.
5. For timeout/disconnect, confirm no write happened and retry only idempotent read/degraded paths.

## 9. Model failures and cost

- Missing key or HTTP failure returns an explicit error; it must not be presented as a successful script result.
- Schema/tool failure gets at most one repair attempt, then falls back to human processing.
- Token counts come from actual API usage. Cost is estimated only when per-million rates are configured; otherwise `not_configured_zero` is reported.
- Never copy the key into frontend, database, logs, traces, prompts, reports, or Git.

## 10. Incident grading and postmortem

| Severity | Example | Immediate action |
| --- | --- | --- |
| SEV-1 | duplicate refund, ledger mismatch, cross-customer data leak | stop execution, preserve evidence, disable writes, manual reconciliation with finance/risk |
| SEV-2 | repeated tool/MCP failure, queue dead-letter growth, release gate failure | pause release/canary, degrade to manual, fix and replay from checkpoint |
| SEV-3 | single timeout/retry, webhook delay, single provider unverified alert | query/reconcile, acknowledge alert, monitor |
| SEV-4 | cosmetic UI or documentation issue | record and schedule |

Postmortem template:

1. Summary and customer/financial impact.
2. Detection time, notification, and affected cases/payment IDs.
3. Timeline in UTC with actor/role and trace IDs.
4. Root cause across model, context/memory, prompt, tool, state machine, queue/infra, external provider, human wait.
5. Containment, recovery, evidence of no duplicate side effect and ledger balance.
6. Corrective actions with owner, due date, regression test, and release gate.
7. Explicit unverified items and follow-up owner.

## 11. Known non-production boundaries

Real Sandbox verification for Stripe, PayPal, Adyen, Airwallex, and Checkout.com requires external credentials and is not covered by local adapter/contract tests. Real cloud deployment, production KMS/Vault, public certificates, immutable audit storage, SSO/MFA, and PCI DSS assessment are outside this local demo.
