from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.db import SessionLocal
from app.domain.feature_flags import evaluate_feature_flag
from app.domain.ops import evaluate_threshold_alerts
from app.models import Alert, AuditEvent, Case, Job, Release, ToolTrace, utcnow
from app.services.audit import enqueue_job, record_trace
from app.worker import run_worker_cycle


def _start(client, headers, scenario_key: str):
    response = client.post(
        f"/api/scenarios/{scenario_key}/start",
        headers=headers,
        json={},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_feature_flag_targeting_rollout_and_validation(client, db, login_as):
    release_admin = login_as("release")
    updated = client.patch(
        "/api/feature-flags/hybrid_policy_retrieval",
        headers=release_admin,
        json={
            "enabled": True,
            "rollout_percent": 0,
            "target": {
                "user_ids": "usr_operator",
                "case_ids": ["case_allow_1"],
                "customer_ids": ["cus_daniel"],
                "exclude_case_ids": ["case_deny_1"],
            },
        },
    )
    assert updated.status_code == 200, updated.text
    target = updated.json()["flag"]["target"]
    assert target["user_ids"] == ["usr_operator"]
    assert target["case_ids"] == ["case_allow_1"]
    assert target["customer_ids"] == ["cus_daniel"]

    allowed_customer = client.post(
        "/api/feature-flags/hybrid_policy_retrieval/evaluate",
        headers=release_admin,
        json={"customer_id": "cus_daniel"},
    )
    assert allowed_customer.status_code == 200
    assert allowed_customer.json()["enabled"] is True
    assert allowed_customer.json()["reason"] == "target_allowlist"
    assert allowed_customer.json()["target_matched"] is True

    allowed_case = client.post(
        "/api/feature-flags/hybrid_policy_retrieval/evaluate",
        headers=release_admin,
        json={"case_id": "case_allow_1"},
    )
    assert allowed_case.json()["enabled"] is True

    excluded_case = client.post(
        "/api/feature-flags/hybrid_policy_retrieval/evaluate",
        headers=release_admin,
        json={"case_id": "case_deny_1"},
    )
    assert excluded_case.json()["enabled"] is False
    assert excluded_case.json()["reason"] == "case_excluded"

    unknown = client.post(
        "/api/feature-flags/hybrid_policy_retrieval/evaluate",
        headers=release_admin,
        json={"customer_id": "cus_unknown"},
    )
    assert unknown.json()["enabled"] is False
    assert unknown.json()["reason"] == "rollout_0_percent"

    disabled = client.patch(
        "/api/feature-flags/hybrid_policy_retrieval",
        headers=release_admin,
        json={"enabled": False},
    )
    assert disabled.status_code == 200
    disabled_eval = client.post(
        "/api/feature-flags/hybrid_policy_retrieval/evaluate",
        headers=release_admin,
        json={"customer_id": "cus_daniel"},
    )
    assert disabled_eval.json()["enabled"] is False
    assert disabled_eval.json()["reason"] == "disabled"

    invalid = client.patch(
        "/api/feature-flags/hybrid_policy_retrieval",
        headers=release_admin,
        json={"target": {"user_ids": {"bad": "type"}}},
    )
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "validation_error"

    rollout = client.patch(
        "/api/feature-flags/hybrid_policy_retrieval",
        headers=release_admin,
        json={"enabled": True, "rollout_percent": 50, "target": {}},
    )
    assert rollout.status_code == 200
    first = evaluate_feature_flag(
        db,
        "hybrid_policy_retrieval",
        customer_id="cus_daniel",
    )
    second = evaluate_feature_flag(
        db,
        "hybrid_policy_retrieval",
        customer_id="cus_daniel",
    )
    assert first["bucket"] == second["bucket"]
    assert first["enabled"] == second["enabled"]
    decisions = [
        evaluate_feature_flag(
            db,
            "hybrid_policy_retrieval",
            customer_id=f"cus_stable_{index}",
        )
        for index in range(40)
    ]
    assert {item["enabled"] for item in decisions} == {True, False}
    assert all(item["reason"] in {"rollout_bucket", "outside_rollout_bucket"} for item in decisions)

    missing = evaluate_feature_flag(db, "flag_that_does_not_exist")
    assert missing["enabled"] is False
    assert missing["reason"] == "flag_not_found"


def test_feature_flag_changes_case_execution_and_trace_shape(client, db, login_as):
    operator = login_as("operator")
    release_admin = login_as("release")
    configured = client.patch(
        "/api/feature-flags/multi_agent_orchestration",
        headers=release_admin,
        json={
            "enabled": True,
            "rollout_percent": 0,
            "target": {"customer_ids": ["cus_daniel"]},
        },
    )
    assert configured.status_code == 200, configured.text

    multi_case = _start(client, operator, "saas_duplicate_charge")
    assert multi_case["execution_mode"] == "multi_agent"
    assert len(multi_case["agents"]) == 3
    decision = multi_case["feature_flags"]["multi_agent_orchestration"]
    assert decision["enabled"] is True
    assert decision["reason"] == "target_allowlist"
    assert multi_case["release"]["version"] == "1.0.0"
    assert multi_case["release"]["cohort"] == "active"

    single_case = _start(client, operator, "saas_renewal_3ds")
    assert single_case["execution_mode"] == "single_agent"
    assert len(single_case["agents"]) == 1
    assert single_case["agents"][0]["id"] == "coordinator"
    assert single_case["agents"][0]["specialists_enabled"] is False
    decision = single_case["feature_flags"]["multi_agent_orchestration"]
    assert decision["enabled"] is False
    assert decision["reason"] == "rollout_0_percent"

    spans = list(
        db.scalars(
            select(ToolTrace).where(ToolTrace.case_id == single_case["id"])
        )
    )
    tool_names = {span.tool_name for span in spans}
    assert "agent.single_agent_consolidated" in tool_names
    assert "policy.hybrid_retrieve" not in tool_names
    assert "risk.evaluate" not in tool_names
    assert all(span.agent_name == "Coordinator Agent" for span in spans)


def test_release_cohort_metrics_and_canary_auto_rollback(client, db, login_as):
    operator = login_as("operator")
    release_admin = login_as("release")
    active_case = _start(client, operator, "saas_duplicate_charge")
    assert active_case["release_version"] == "1.0.0"
    assert active_case["release_cohort"] == "active"

    canary_response = client.post(
        "/api/releases/canary",
        headers=release_admin,
        json={"version": "1.1.0-canary", "traffic_percent": 100},
    )
    assert canary_response.status_code == 200, canary_response.text
    canary_id = canary_response.json()["release"]["id"]

    canary_case = _start(client, operator, "fintech_high_risk_review")
    assert canary_case["release_version"] == "1.1.0-canary"
    assert canary_case["release_cohort"] == "canary"

    before = client.get("/api/releases", headers=release_admin)
    assert before.status_code == 200, before.text
    payload = before.json()
    active_item = next(item for item in payload["releases"] if item["version"] == "1.0.0")
    canary_item = next(item for item in payload["releases"] if item["id"] == canary_id)
    assert active_item["metrics_by_cohort"]["active"]["case_sample_size"] == 1
    assert canary_item["metrics_by_cohort"]["canary"]["case_sample_size"] == 1
    assert canary_item["comparison"]["baseline_version"] == "1.0.0"
    assert canary_item["comparison"]["candidate_version"] == "1.1.0-canary"
    assert canary_item["comparison"]["delta"]["p95_latency_ms"] >= 0
    assert payload["gate"]["max_p95_latency_ms"] == 5000
    assert payload["gate"]["min_task_success_rate"] == 0.50

    record_trace(
        db,
        trace_id=canary_case["trace_id"],
        case_id=canary_case["id"],
        agent_name="Release Probe",
        tool_name="probe.simulated_failure",
        status="failed",
        duration_ms=5200,
        error_type="probe_failure",
    )
    db.commit()

    triggered = client.get("/api/releases", headers=release_admin)
    assert triggered.status_code == 200, triggered.text
    triggered_payload = triggered.json()
    rollback_event = next(
        item for item in triggered_payload["auto_rollbacks"] if item["release_id"] == canary_id
    )
    assert rollback_event["version"] == "1.1.0-canary"
    assert rollback_event["restored_release"] == "1.0.0"
    assert any("error_rate" in item for item in rollback_event["failures"])
    assert any("p95_latency_ms" in item for item in rollback_event["failures"])
    rolled = next(item for item in triggered_payload["releases"] if item["id"] == canary_id)
    assert rolled["status"] == "rollback_required"
    assert rolled["traffic_percent"] == 0
    assert rolled["rolled_back_at"]
    assert rolled["rollback_reason"].startswith("自动回滚触发")
    active_now = next(item for item in triggered_payload["releases"] if item["version"] == "1.0.0")
    assert active_now["status"] == "active"
    assert any(
        item["type"] == "release_auto_rollback" and item["status"] == "open"
        for item in triggered_payload["alerts"]["items"]
    )

    fresh = client.get("/api/releases", headers=release_admin).json()
    persisted = next(item for item in fresh["releases"] if item["id"] == canary_id)
    assert persisted["status"] == "rollback_required"
    assert fresh["auto_rollbacks"] == []

    next_case = _start(client, operator, "product_orchestration_settlement")
    assert next_case["release_version"] == "1.0.0"
    assert next_case["release_cohort"] == "active"


def test_worker_restores_previous_release_after_active_health_failure(client, db, login_as):
    operator = login_as("operator")
    release_admin = login_as("release")
    created = client.post(
        "/api/releases/canary",
        headers=release_admin,
        json={"version": "1.2.0-worker-rollback", "traffic_percent": 100},
    )
    assert created.status_code == 200, created.text
    release_id = created.json()["release"]["id"]
    case = _start(client, operator, "saas_renewal_3ds")
    assert case["release_version"] == "1.2.0-worker-rollback"
    assert case["release_cohort"] == "canary"

    promoted = client.post(
        f"/api/releases/{release_id}/promote",
        headers=release_admin,
        json={},
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["release"]["status"] == "active"

    record_trace(
        db,
        trace_id=case["trace_id"],
        case_id=case["id"],
        agent_name="Worker Probe",
        tool_name="probe.failed_after_promotion",
        status="error",
        duration_ms=120,
        error_type="promotion_probe_failure",
    )
    db.commit()

    with SessionLocal() as worker_db:
        result = run_worker_cycle(worker_db)
        worker_db.commit()
    assert result["release_auto_rollback_count"] == 1
    event = result["release_auto_rollbacks"][0]
    assert event["release_id"] == release_id
    assert event["restored_release"] == "1.0.0"

    db.expire_all()
    failed_release = db.get(Release, release_id)
    baseline = db.get(Release, "rel_2026_12_14_v1")
    assert failed_release is not None and failed_release.status == "rollback_required"
    assert baseline is not None and baseline.status == "active"
    assert baseline.stage == "production"
    assert baseline.traffic_percent == 100
    assert db.scalar(
        select(Alert).where(
            Alert.type == "release_auto_rollback",
            Alert.id == f"rel_auto_rollback_{release_id}",
        )
    )


def test_threshold_alerts_trigger_deduplicate_resolve_and_audit(db):
    now = utcnow()
    for index in range(51):
        db.add(
            Job(
                id=f"job_threshold_{index:03d}",
                kind="drill.queue_probe",
                payload_json={},
                status="queued",
                run_at=now + timedelta(hours=2),
                idempotency_key=f"threshold-{index}",
            )
        )
    db.add(
        Job(
            id="job_threshold_dead",
            kind="drill.queue_probe",
            payload_json={},
            status="dead_letter",
            run_at=now,
            idempotency_key="threshold-dead",
        )
    )
    db.add(
        Case(
            id="case_threshold_stalled",
            scenario_key="saas_renewal_3ds",
            title="Threshold stalled case",
            customer_id="cus_daniel",
            status="EXECUTING",
            trace_id="trc_threshold_stalled",
            updated_at=now - timedelta(minutes=31),
        )
    )
    db.commit()

    first = evaluate_threshold_alerts(db, now=now)
    db.commit()
    first_ids = {item["id"] for item in first}
    assert {
        "threshold_queue_backlog",
        "threshold_dead_letter",
        "threshold_case_state_stalled",
    } <= first_ids
    assert all(item["deduplicated"] is False for item in first if item["id"] in first_ids)

    queue_alert = db.get(Alert, "threshold_queue_backlog")
    assert queue_alert is not None
    assert queue_alert.status == "open"
    assert queue_alert.severity == "medium"
    assert queue_alert.evidence_json["metric"] == "jobs_queued"
    assert queue_alert.evidence_json["value"] == 51
    assert queue_alert.evidence_json["threshold"] == 50
    assert queue_alert.evidence_json["runbook"] == "/runbook#queue-backlog"
    assert queue_alert.evidence_json["local_only"] is True

    second = evaluate_threshold_alerts(db, now=now)
    db.commit()
    second_queue = next(item for item in second if item["id"] == "threshold_queue_backlog")
    assert second_queue["deduplicated"] is True
    assert db.scalar(select(Alert).where(Alert.id == "threshold_queue_backlog"))

    triggered_audits = list(
        db.scalars(
            select(AuditEvent).where(
                AuditEvent.action == "alert.auto_triggered",
                AuditEvent.object_id == "threshold_queue_backlog",
            )
        )
    )
    assert len(triggered_audits) == 1
    assert triggered_audits[0].actor_id == "threshold-monitor"
    assert triggered_audits[0].payload_json["value"] == 51

    for job in db.scalars(select(Job).where(Job.status == "queued")):
        job.status = "completed"
    dead = db.get(Job, "job_threshold_dead")
    assert dead is not None
    dead.status = "completed"
    stalled = db.get(Case, "case_threshold_stalled")
    assert stalled is not None
    stalled.status = "RESOLVED"
    db.commit()

    third = evaluate_threshold_alerts(db, now=now)
    db.commit()
    third_ids = {item["id"] for item in third}
    assert "threshold_queue_backlog" not in third_ids
    assert db.get(Alert, "threshold_queue_backlog").status == "resolved"
    assert db.get(Alert, "threshold_dead_letter").status == "resolved"
    assert db.get(Alert, "threshold_case_state_stalled").status == "resolved"
    resolved_audits = list(
        db.scalars(
            select(AuditEvent).where(
                AuditEvent.action == "alert.auto_resolved",
                AuditEvent.object_id == "threshold_queue_backlog",
            )
        )
    )
    assert len(resolved_audits) == 1
    assert resolved_audits[0].payload_json["value"] == 0

    fourth = evaluate_threshold_alerts(db, now=now)
    db.commit()
    assert "threshold_queue_backlog" not in {item["id"] for item in fourth}
    assert (
        len(
            list(
                db.scalars(
                    select(AuditEvent).where(
                        AuditEvent.action == "alert.auto_resolved",
                        AuditEvent.object_id == "threshold_queue_backlog",
                    )
                )
            )
        )
        == 1
    )


def test_worker_cycle_emits_threshold_alerts(db):
    now = utcnow()
    for index in range(51):
        db.add(
            Job(
                id=f"job_worker_threshold_{index:03d}",
                kind="drill.queue_probe",
                payload_json={},
                status="queued",
                run_at=now + timedelta(hours=2),
                idempotency_key=f"worker-threshold-{index}",
            )
        )
    db.commit()

    with SessionLocal() as worker_db:
        result = run_worker_cycle(worker_db, now=now)
        worker_db.commit()
    assert result["threshold_alert_count"] >= 1
    assert "threshold_queue_backlog" in {
        item["id"] for item in result["threshold_alerts"]
    }
    with SessionLocal() as verify_db:
        alert = verify_db.get(Alert, "threshold_queue_backlog")
        assert alert is not None
        assert alert.status == "open"
        assert alert.source == "threshold_monitor"
