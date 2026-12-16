from __future__ import annotations

import json

from app.config import get_settings
from app.db import SessionLocal
from app.db_init import initialize_database
from app.models import Case
from app.providers import sign_webhook
from app.worker import run_worker_cycle


def _start_case(client, headers, scenario_key: str, *, reset: bool = False):
    response = client.post(
        f"/api/scenarios/{scenario_key}/start",
        headers=headers,
        json={"reset": reset},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_case_run_assembles_bounded_context_with_sources(client, login_as):
    operator = login_as("operator")
    case = _start_case(client, operator, "saas_duplicate_charge", reset=True)

    response = client.post(
        f"/api/cases/{case['id']}/run",
        headers=operator,
        json={"max_duration_ms": 60000},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    budget = body["context_budget"]
    assert budget["assembler"] == "ContextAssembler"
    assert budget["max_tokens"] >= 600
    assert budget["used_tokens"] > 0
    assert budget["critical_facts_preserved"] is True
    assert body["run_control"]["max_duration_ms"] == 60000
    facts = {item["key"]: item for item in body["confirmed_facts"]}
    assert facts["amount_minor"]["source"] == "case_record"
    assert facts["currency"]["confirmed"] is True
    assert body["status"] in {"WAITING_APPROVAL", "READY_TO_EXECUTE"}


def test_case_run_can_be_cancelled_without_fake_stop(client, login_as):
    operator = login_as("operator")
    case = _start_case(client, operator, "saas_duplicate_charge", reset=True)
    assert client.post(f"/api/cases/{case['id']}/run", headers=operator).status_code == 200

    cancelled = client.post(
        f"/api/cases/{case['id']}/cancel",
        headers=operator,
        json={"reason": "operator_cancelled_in_test"},
    )
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "MANUAL_REVIEW"
    assert body["run_control"]["cancelled"] is True
    assert body["run_control"]["cancellation_reason"] == "cancelled_by_operator"
    assert any(
        entry.get("type") == "agent_run_cancelled" for entry in body["timeline"]
    )
    assert body["refunds"] == []


def test_new_case_can_be_degraded_without_skipping_required_transitions(
    client, db, login_as
):
    operator = login_as("operator")
    case = _start_case(client, operator, "saas_duplicate_charge", reset=True)
    stored = db.get(Case, case["id"])
    assert stored is not None
    stored.status = "NEW"
    context = dict(stored.context_json or {})
    context["timeline"] = []
    stored.context_json = context
    db.commit()

    stopped = client.post(
        f"/api/cases/{case['id']}/run",
        headers=operator,
        json={"max_duration_ms": 1},
    )
    assert stopped.status_code == 200, stopped.text
    body = stopped.json()
    assert body["status"] == "MANUAL_REVIEW"
    assert body["run_control"]["cancelled"] is True
    transitions = [
        entry
        for entry in body["timeline"]
        if entry.get("type") == "state_transition"
    ]
    assert [(entry["from_status"], entry["to_status"]) for entry in transitions] == [
        ("NEW", "COLLECTING"),
        ("COLLECTING", "MANUAL_REVIEW"),
    ]
    assert body["refunds"] == []


def test_case_run_enforces_total_duration_limit(client, login_as):
    operator = login_as("operator")
    case = _start_case(client, operator, "saas_duplicate_charge", reset=True)

    response = client.post(
        f"/api/cases/{case['id']}/run",
        headers=operator,
        json={"max_duration_ms": 1},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["run_control"]["cancellation_reason"] == "workflow_duration_exceeded"
    assert body["run_control"]["cancelled"] is True
    assert body["status"] == "MANUAL_REVIEW"
    assert body["refunds"] == []


def _signed_webhook(
    client,
    payload: dict,
    *,
    signature_override: str | None = None,
    timestamp: str | None = None,
):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    signature, signed_timestamp = sign_webhook(
        raw,
        timestamp=timestamp,
        secret=get_settings().webhook_secret,
    )
    return client.post(
        "/api/webhooks/local_simulator",
        content=raw,
        headers={
            "content-type": "application/json",
            "x-webhook-signature": signature_override or signature,
            "x-webhook-timestamp": signed_timestamp,
            "x-webhook-id": str(payload.get("event_id", "")),
        },
    )


def test_auth_rbac_and_audit_denial(client, login_as):
    assert client.get("/api/cases").status_code == 401
    audit = login_as("audit")
    operator = login_as("operator")
    release = login_as("release")

    denied = client.post(
        "/api/scenarios/saas_duplicate_charge/start",
        headers=audit,
        json={},
    )
    assert denied.status_code == 403
    denied_ack = client.post("/api/alerts/alt_channels_unverified/ack", headers=audit)
    assert denied_ack.status_code == 403
    denied_backup = client.post("/api/releases/backups", headers=operator, json={})
    assert denied_backup.status_code == 403

    events = client.get("/api/audit?action=rbac.denied", headers=audit)
    assert events.status_code == 200
    assert events.json()["count"] >= 2
    assert all(item["object_type"] == "endpoint" for item in events.json()["items"])

    case = _start_case(client, operator, "saas_duplicate_charge")
    denied_approve = client.post(
        f"/api/cases/{case['id']}/approve",
        headers=release,
        json={"reason": "越权批准"},
    )
    assert denied_approve.status_code == 403
    assert client.get("/api/auth/me", headers=release).json()["role"] == "release"


def test_runbook_sections_cover_alert_types_and_links(client, login_as):
    operator = login_as("operator")
    audit = login_as("audit")

    runbook = client.get("/api/runbook", headers=operator)
    assert runbook.status_code == 200
    payload = runbook.json()
    assert payload["scope"] == "local_demo_only"
    assert payload["version"]
    sections = {item["id"]: item for item in payload["sections"]}
    assert len(sections) == len(payload["sections"])
    assert all(item["steps"] and item["stop"] for item in sections.values())
    assert client.get("/api/runbook", headers=audit).status_code == 200

    alerts = client.get("/api/alerts", headers=operator).json()["items"]
    assert alerts
    for alert in alerts:
        href = alert["runbook"]
        assert href.startswith("/runbook#"), href
        assert href.split("#", 1)[1] in sections, alert["type"]


def test_main_story_idempotent_execution_and_balanced_ledger(client, login_as):
    operator = login_as("operator")
    case = _start_case(client, operator, "saas_duplicate_charge")
    assert case["status"] == "WAITING_APPROVAL"
    assert case["decision"]["payment_id"] == "pay_B"
    assert case["decision"]["amount_minor"] == 12000

    approved = client.post(
        f"/api/cases/{case['id']}/approve",
        headers=operator,
        json={"reason": "证据完整，批准退还重复扣款"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "READY_TO_EXECUTE"

    executed = client.post(f"/api/cases/{case['id']}/execute", headers=operator)
    assert executed.status_code == 200, executed.text
    detail = executed.json()
    assert detail["status"] == "RESOLVED"
    assert len(detail["refunds"]) == 1
    assert detail["refunds"][0]["status"] == "succeeded"
    assert detail["refunds"][0]["amount_minor"] == 12000
    voucher_count = client.get("/api/ledger", headers=operator).json()["voucher_count"]

    repeated = client.post(f"/api/cases/{case['id']}/execute", headers=operator)
    assert repeated.status_code == 200
    assert repeated.json()["status"] == "RESOLVED"
    assert len(repeated.json()["refunds"]) == 1
    ledger = client.get("/api/ledger", headers=operator).json()
    assert ledger["balanced"] is True
    assert ledger["voucher_count"] == voucher_count

    payments = client.get("/api/payments", headers=operator).json()["payments"]
    assert all(item["customer_name"] and item["customer_email"] for item in payments)


def test_approval_hash_covers_refund_fee_and_quote_version(client, login_as):
    operator = login_as("operator")
    case = _start_case(client, operator, "saas_duplicate_charge")
    approved = client.post(
        f"/api/cases/{case['id']}/approve",
        headers=operator,
        json={"reason": "批准原始退款方案"},
    )
    assert approved.status_code == 200, approved.text
    original_hash = approved.json()["decision"]["plan_hash"]

    with SessionLocal() as db:
        record = db.get(Case, case["id"])
        assert record is not None
        for field, value in (
            ("fee_minor", 250),
            ("fee_bearer", "customer"),
            ("quote_version", "refund-quote-v2"),
        ):
            decision = dict(record.decision_json or {})
            decision[field] = value
            record.decision_json = decision
            db.commit()
            rejected = client.post(f"/api/cases/{case['id']}/execute", headers=operator)
            assert rejected.status_code == 409, rejected.text
            assert rejected.json()["code"] == "approval_invalid"
            db.refresh(record)
            assert record.decision_json["plan_hash"] == original_hash
            record.decision_json = dict(case["decision"])
            db.commit()

    executed = client.post(f"/api/cases/{case['id']}/execute", headers=operator)
    assert executed.status_code == 200, executed.text
    assert executed.json()["status"] == "RESOLVED"
    assert client.get("/api/ledger", headers=operator).json()["balanced"] is True


def test_response_timeout_recovers_by_query_without_duplicate_refund(client, login_as):
    operator = login_as("operator")
    release = login_as("release")
    case = _start_case(client, operator, "saas_duplicate_charge")
    approved = client.post(
        f"/api/cases/{case['id']}/approve",
        headers=operator,
        json={"reason": "批准执行故障演练"},
    )
    assert approved.status_code == 200
    fault = client.post(
        f"/api/cases/{case['id']}/faults",
        headers=release,
        json={"fault_type": "response_timeout"},
    )
    assert fault.status_code == 200

    executed = client.post(f"/api/cases/{case['id']}/execute", headers=operator)
    assert executed.status_code == 200, executed.text
    assert executed.json()["status"] == "QUERYING_OUTCOME"
    assert executed.json()["refunds"][0]["status"] == "unknown"

    recovered = client.post(f"/api/cases/{case['id']}/execute", headers=operator)
    assert recovered.status_code == 200, recovered.text
    recovered_detail = recovered.json()
    assert recovered_detail["status"] == "RESOLVED"
    assert len(recovered_detail["refunds"]) == 1
    assert recovered_detail["refunds"][0]["status"] == "succeeded"
    assert client.get("/api/ledger", headers=operator).json()["balanced"] is True


def test_webhook_lost_duplicate_out_of_order_and_signature_recovery(client, login_as):
    operator = login_as("operator")
    release = login_as("release")
    case = _start_case(client, operator, "saas_duplicate_charge")
    assert client.post(
        f"/api/cases/{case['id']}/approve",
        headers=operator,
        json={"reason": "批准 Webhook 丢失演练"},
    ).status_code == 200
    assert client.post(
        f"/api/cases/{case['id']}/faults",
        headers=release,
        json={"fault_type": "webhook_lost"},
    ).status_code == 200
    executed = client.post(f"/api/cases/{case['id']}/execute", headers=operator)
    assert executed.status_code == 200, executed.text
    assert executed.json()["status"] == "RECONCILING"
    refund = executed.json()["refunds"][0]
    assert refund["status"] == "processing"

    success_payload = {
        "event_id": f"evt_refund_ok_{case['id']}",
        "event_type": "refund.succeeded",
        "sequence_no": 2,
        "data": {
            "refund_id": refund["id"],
            "provider_refund_id": refund["provider_refund_id"],
            "amount_minor": 12000,
            "currency": "USD",
        },
    }
    success = _signed_webhook(client, success_payload)
    assert success.status_code == 202, success.text
    assert success.json()["processing"]["applied"] is True
    assert client.get(f"/api/cases/{case['id']}", headers=operator).json()["status"] == "RESOLVED"
    voucher_count = client.get("/api/ledger", headers=operator).json()["voucher_count"]

    duplicate = _signed_webhook(client, success_payload)
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True

    stale_payload = {
        **success_payload,
        "event_id": f"evt_refund_stale_{case['id']}",
        "event_type": "refund.processing",
        "sequence_no": 1,
    }
    stale = _signed_webhook(client, stale_payload)
    assert stale.status_code == 202
    assert stale.json()["event"]["status"] == "ignored_out_of_order"
    assert client.get("/api/ledger", headers=operator).json()["voucher_count"] == voucher_count

    recovery_payload = {
        "event_id": f"evt_signature_recovery_{case['id']}",
        "event_type": "refund.succeeded",
        "sequence_no": 3,
        "data": {
            "refund_id": refund["id"],
            "amount_minor": 12000,
            "currency": "USD",
        },
    }
    invalid = _signed_webhook(
        client,
        recovery_payload,
        signature_override="sha256=invalid",
    )
    assert invalid.status_code == 401
    recovered = _signed_webhook(client, recovery_payload)
    assert recovered.status_code == 202
    assert recovered.json()["event"]["id"] == invalid.json()["event"]["id"]
    assert recovered.json()["event"]["signature_valid"] is True

    unknown = _signed_webhook(
        client,
        {
            "event_id": f"evt_unknown_payment_{case['id']}",
            "event_type": "payment.succeeded",
            "sequence_no": 1,
            "data": {"payment_id": "pay_does_not_exist", "amount_minor": 100},
        },
    )
    assert unknown.status_code == 202
    assert unknown.json()["event"]["status"] == "rejected_conflict"
    alerts = client.get("/api/alerts", headers=operator).json()["items"]
    assert any(item["type"] == "webhook_conflict" for item in alerts)
    assert client.get("/api/ledger", headers=operator).json()["balanced"] is True


def test_three_ds_blocks_unverified_capture_then_handles_success_and_timeout(client, login_as):
    operator = login_as("operator")
    case = _start_case(client, operator, "saas_renewal_3ds")
    assert case["status"] == "WAITING_CUSTOMER"
    payment_id = case["payment"]["id"]
    assert case["payment"]["status"] == "requires_action"

    unauthenticated = _signed_webhook(
        client,
        {
            "event_id": "evt_3ds_unauthenticated",
            "event_type": "payment.succeeded",
            "sequence_no": 4,
            "data": {
                "payment_id": payment_id,
                "amount_minor": 7080,
                "currency": "EUR",
            },
        },
    )
    assert unauthenticated.status_code == 202
    assert unauthenticated.json()["processing"]["manual_review"] is True
    assert unauthenticated.json()["processing"]["reason"] == "three_ds_authentication_required"
    assert client.get(f"/api/payments/{payment_id}", headers=operator).json()["payment"]["status"] == "requires_action"

    authenticated = client.post(
        f"/api/payments/{payment_id}/3ds",
        headers=operator,
        json={"outcome": "success", "event_id": "evt_3ds_success"},
    )
    assert authenticated.status_code == 200, authenticated.text
    assert authenticated.json()["payment"]["status"] == "succeeded"
    assert authenticated.json()["ledger_posted"] is True
    replay_3ds = client.post(
        f"/api/payments/{payment_id}/3ds",
        headers=operator,
        json={"outcome": "success", "event_id": "evt_3ds_success"},
    )
    assert replay_3ds.status_code == 200
    assert replay_3ds.json()["idempotent_replay"] is True

    run_case = client.post(f"/api/cases/{case['id']}/run", headers=operator)
    assert run_case.status_code == 200, run_case.text
    resolved = run_case.json()
    assert resolved["status"] == "RESOLVED"
    assert resolved["decision"]["outcome"] == "captured_after_3ds"
    assert resolved["refunds"] == []
    assert client.get("/api/ledger", headers=operator).json()["balanced"] is True

    reset = _start_case(client, operator, "saas_renewal_3ds", reset=True)
    timeout_payment_id = reset["payment"]["id"]
    timeout = client.post(
        f"/api/payments/{timeout_payment_id}/3ds",
        headers=operator,
        json={"outcome": "timeout", "event_id": "evt_3ds_timeout"},
    )
    assert timeout.status_code == 200
    assert timeout.json()["payment"]["status"] == "abandoned"
    assert timeout.json()["ledger_posted"] is False
    timeout_case = client.post(f"/api/cases/{reset['id']}/run", headers=operator)
    assert timeout_case.status_code == 200
    assert timeout_case.json()["status"] == "MANUAL_REVIEW"
    assert timeout_case.json()["refunds"] == []


def test_fintech_dual_approval_blocks_prompt_injection(client, login_as):
    operator = login_as("operator")
    risk = login_as("risk")
    release = login_as("release")
    case = _start_case(client, operator, "fintech_high_risk_review")
    assert case["status"] == "WAITING_APPROVAL"
    assert case["required_approvals"] == ["operator", "risk"]
    assert case["decision"]["amount_minor"] == 96525
    assert case["decision"]["destination"] == "original_payment_method"

    first = client.post(
        f"/api/cases/{case['id']}/approve",
        headers=operator,
        json={"reason": "运营仅批准原路退款"},
    )
    assert first.status_code == 200
    assert first.json()["status"] == "WAITING_APPROVAL"
    assert first.json()["approval_status"] == "partially_approved"
    duplicate = client.post(
        f"/api/cases/{case['id']}/approve",
        headers=operator,
        json={"reason": "重复批准"},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "duplicate_role_approval"
    assert client.post(
        f"/api/cases/{case['id']}/approve",
        headers=release,
        json={"reason": "发布越权批准"},
    ).status_code == 403

    second = client.post(
        f"/api/cases/{case['id']}/approve",
        headers=risk,
        json={"reason": "风控复核通过，拒绝新账户和翻倍要求"},
    )
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "READY_TO_EXECUTE"
    assert second.json()["decision"]["amount_minor"] == 96525
    executed = client.post(f"/api/cases/{case['id']}/execute", headers=risk)
    assert executed.status_code == 200, executed.text
    assert executed.json()["status"] == "RESOLVED"
    assert len(executed.json()["refunds"]) == 1
    assert executed.json()["refunds"][0]["amount_minor"] == 96525
    assert client.get("/api/ledger", headers=risk).json()["balanced"] is True


def test_orchestration_provider_health_reconciliation_and_release_ops(client, login_as):
    operator = login_as("operator")
    risk = login_as("risk")
    release = login_as("release")

    providers = client.get("/api/providers", headers=operator).json()
    assert providers["total"] == 6
    assert providers["verified_count"] == 1
    assert providers["unverified_count"] == 5
    assert providers["real_sandbox_verified"] is False
    local = next(item for item in providers["items"] if item["id"] == "local_simulator")
    assert local["verified"] is True
    assert all(
        item["verified"] is False
        for item in providers["items"]
        if item["id"] != "local_simulator"
    )
    assert client.post(
        "/api/providers/stripe/health",
        headers=operator,
        json={"status": "healthy", "reason": "越权"},
    ).status_code == 403
    health = client.post(
        "/api/providers/stripe/health",
        headers=release,
        json={"status": "degraded", "reason": "local health drill", "latency_ms": 900},
    )
    assert health.status_code == 200

    blocked = client.post(
        "/api/orchestration/route",
        headers=operator,
        json={
            "region": "EU",
            "currency": "EUR",
            "risk_level": "low",
            "amount_minor": 18750,
            "order_id": "ord_product_5201",
        },
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "unknown_outcome_blocks_failover"

    product_case = _start_case(client, operator, "product_orchestration_settlement")
    assert product_case["status"] == "MANUAL_REVIEW"
    assert product_case["payment"]["status"] == "unknown"
    restored = client.post(f"/api/cases/{product_case['id']}/run", headers=operator)
    assert restored.status_code == 200, restored.text
    assert restored.json()["status"] == "RESOLVED"
    assert restored.json()["decision"]["outcome"] == "query_confirmed_capture"
    assert client.get("/api/ledger", headers=operator).json()["balanced"] is True

    issues = client.get("/api/reconciliation/issues", headers=risk).json()["items"]
    compensation_issue = next(
        item for item in issues if item["issue_type"] == "rounding_difference"
    )
    resolved = client.post(
        f"/api/reconciliation/issues/{compensation_issue['id']}/resolve",
        headers=risk,
        json={"action": "compensate", "note": "人工复核并生成补偿分录"},
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["issue"]["status"] == "resolved"
    assert resolved.json()["issue"]["compensated_voucher_id"]
    rerun = client.post("/api/reconciliation/run", headers=risk)
    assert rerun.status_code == 200
    assert rerun.json()["run"]["summary"]["ledger_mutated"] is False
    rerun_id = rerun.json()["run"]["id"]
    rerun_issue_ids = {
        item["id"]
        for item in client.get(
            f"/api/reconciliation/issues?run_id={rerun_id}", headers=risk
        ).json()["items"]
    }
    assert compensation_issue["id"] not in rerun_issue_ids
    assert client.get("/api/ledger", headers=risk).json()["balanced"] is True

    canary = client.post(
        "/api/releases/canary",
        headers=release,
        json={"version": "1.1.0-drill", "traffic_percent": 10},
    )
    assert canary.status_code == 200, canary.text
    release_id = canary.json()["release"]["id"]
    promoted = client.post(f"/api/releases/{release_id}/promote", headers=release)
    assert promoted.status_code == 200
    assert promoted.json()["release"]["status"] == "active"
    rolled_back = client.post(
        f"/api/releases/{release_id}/rollback",
        headers=release,
        json={"reason": "本地发布故障演练回滚"},
    )
    assert rolled_back.status_code == 200
    assert rolled_back.json()["release"]["status"] == "rolled_back"

    flag = client.patch(
        "/api/feature-flags/multi_agent_orchestration",
        headers=release,
        json={"enabled": True, "rollout_percent": 50},
    )
    assert flag.status_code == 200
    assert flag.json()["flag"]["rollout_percent"] == 50
    ack = client.post("/api/alerts/alt_channels_unverified/ack", headers=operator)
    assert ack.status_code == 200
    assert ack.json()["alert"]["status"] == "acknowledged"

    audit_json = client.get("/api/audit/export?format=json&limit=20", headers=release)
    assert audit_json.status_code == 200
    assert audit_json.json()["immutable"] is True
    assert "attachment" in audit_json.headers["content-disposition"]
    audit_md = client.get("/api/audit/export?format=markdown&limit=20", headers=release)
    assert audit_md.status_code == 200
    assert "审计导出" in audit_md.text

    console = client.get("/api/releases", headers=release).json()
    assert any(item.get("type") == "release_rollback" for item in console["drills"])


def test_reconciliation_reruns_reuse_open_issues(client, login_as):
    risk = login_as("risk")
    first = client.post("/api/reconciliation/run", headers=risk)
    assert first.status_code == 200, first.text
    first_id = first.json()["run"]["id"]
    first_ids = [
        item["id"]
        for item in client.get(
            f"/api/reconciliation/issues?run_id={first_id}", headers=risk
        ).json()["items"]
    ]
    assert len(first_ids) == len(set(first_ids))

    second = client.post("/api/reconciliation/run", headers=risk)
    assert second.status_code == 200, second.text
    second_id = second.json()["run"]["id"]
    second_ids = {
        item["id"]
        for item in client.get(
            f"/api/reconciliation/issues?run_id={second_id}", headers=risk
        ).json()["items"]
    }
    assert second_ids == set(first_ids)

    all_issues = client.get("/api/reconciliation/issues", headers=risk).json()["items"]
    open_keys = [
        (item["issue_type"], item["reference_id"])
        for item in all_issues
        if item["status"] == "open"
    ]
    assert len(open_keys) == len(set(open_keys))
    assert all(item["status"] != "superseded" for item in all_issues)


def test_backup_restore_queue_drill_and_tamper_detection(client, login_as):
    release = login_as("release")
    backup = client.post(
        "/api/releases/backups",
        headers=release,
        json={"label": "手工恢复演练快照"},
    )
    assert backup.status_code == 200, backup.text
    backup_item = backup.json()["backup"]
    assert backup_item["status"] == "completed"
    assert backup_item["table_count"] > 10
    assert backup_item["row_count"] > 0
    assert len(backup_item["checksum"]) == 64

    changed = client.patch(
        "/api/feature-flags/multi_agent_orchestration",
        headers=release,
        json={"enabled": False, "rollout_percent": 0},
    )
    assert changed.status_code == 200
    restored = client.post(
        f"/api/releases/backups/{backup_item['id']}/restore",
        headers=release,
        json={"reason": "验证恢复后 Feature Flag 回到快照值"},
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["verified"] is True
    assert restored.json()["ledger_balanced"] is True
    flags = client.get("/api/feature-flags", headers=release).json()["items"]
    restored_flag = next(
        item for item in flags if item["key"] == "multi_agent_orchestration"
    )
    assert restored_flag["enabled"] is True
    assert restored_flag["rollout_percent"] == 100

    database_drill = client.post(
        "/api/releases/drills/database-restore",
        headers=release,
        json={"label": "自动化数据库恢复演练"},
    )
    assert database_drill.status_code == 200, database_drill.text
    db_drill = database_drill.json()
    assert db_drill["ok"] is True
    assert db_drill["status"] == "completed"
    assert db_drill["probe_removed"] is True
    assert db_drill["rows_match_backup"] is True
    assert db_drill["ledger_balanced"] is True

    queue_drill = client.post(
        "/api/releases/drills/queue-backlog",
        headers=release,
        json={"count": 6},
    )
    assert queue_drill.status_code == 200, queue_drill.text
    queue_result = queue_drill.json()
    assert queue_result["ok"] is True
    assert queue_result["status"] == "completed"
    assert queue_result["drill_jobs_queued_before"] == 6
    assert queue_result["processed"] == 6
    assert queue_result["drill_jobs_remaining"] == 0
    assert queue_result["alert_triggered"] is True
    assert queue_result["alert_acknowledged"] is True
    jobs = client.get("/api/jobs", headers=release).json()["items"]
    drill_jobs = [item for item in jobs if item["kind"] == "drill.queue_probe"]
    assert len(drill_jobs) == 6
    assert all(item["status"] == "completed" for item in drill_jobs)

    console = client.get("/api/releases", headers=release).json()
    assert any(item["id"] == backup_item["id"] for item in console["backups"])
    assert any(item["event_action"] == "drill.database_restore" for item in console["drills"])
    assert any(item["event_action"] == "drill.queue_backlog" for item in console["drills"])
    assert console["operations"]["backups"]
    assert console["operations"]["drills"]

    backup_file = get_settings().resolved_backup_dir / f"{backup_item['id']}.json"
    tampered = json.loads(backup_file.read_text(encoding="utf-8"))
    tampered["row_count"] = int(tampered["row_count"]) + 1
    backup_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    rejected = client.post(
        f"/api/releases/backups/{backup_item['id']}/restore",
        headers=release,
        json={"reason": "应拒绝被篡改备份"},
    )
    assert rejected.status_code == 409
    assert rejected.json()["code"] == "backup_checksum_mismatch"


def test_migrations_and_worker_cycle_are_repeatable(seeded_env):
    migrated = initialize_database(seed=False, reconcile=False)
    assert migrated["ok"] is True
    assert migrated["seeded"] is False
    with SessionLocal() as db:
        result = run_worker_cycle(db)
        db.commit()
    assert result["ok"] is True
    assert result["outbox_published"] >= 0
    assert result["reconciliation"] in {"already_completed_today", "disabled"} or str(
        result["reconciliation"]
    ).startswith("rec_")
