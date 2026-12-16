from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import (
    Alert,
    Approval,
    AuditEvent,
    Case,
    EmailOutbox,
    FeatureFlag,
    Job,
    LedgerEntry,
    OutboxEvent,
    Payment,
    ReconciliationIssue,
    ReconciliationRun,
    Refund,
    Release,
    ToolTrace,
    WebhookEvent,
    utcnow,
)
from ..providers import provider_catalog
from ..services.audit import (
    audit_dict,
    enqueue_job,
    lock_for,
    new_id,
    persist_outbox,
    record_audit,
    sanitize_payload,
    trace_dict,
    utc_iso,
)
from .cases import case_detail, list_cases_payload, scenario_cards
from .errors import DomainConflictError, DomainNotFoundError, DomainValidationError
from .feature_flags import normalize_feature_flag_target
from .ledger import trial_balance
from .orchestration import providers_payload
from .runbook import runbook_href
from .refunds import CAPTURED_STATUSES


MAX_ERROR_RATE = 0.05
MAX_TOOL_FAILURE_RATE = 0.10
MAX_P95_LATENCY_MS = 5000
MIN_TASK_SUCCESS_RATE = 0.50
AUTO_ROLLBACK_CONDITION = (
    "fund_safety_violations > 0 OR error_rate > 0.05 OR tool_failure_rate > 0.10 "
    "OR p95_latency_ms > 5000 OR task_success_rate < 0.50"
)


def _p95(values: list[int]) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * 0.95))))
    return ordered[index]


def _case_release_version(case: Case) -> str | None:
    context = case.context_json or {}
    release = context.get("release") if isinstance(context.get("release"), dict) else {}
    value = context.get("release_version") or release.get("version")
    return str(value) if value else None


def _case_release_cohort(case: Case) -> str | None:
    context = case.context_json or {}
    release = context.get("release") if isinstance(context.get("release"), dict) else {}
    value = context.get("release_cohort") or release.get("cohort")
    return str(value).lower() if value else None


def release_metrics_snapshot(db: Session) -> dict[str, Any]:
    return {
        "traces": list(db.scalars(select(ToolTrace))),
        "cases": list(db.scalars(select(Case))),
        "payments": list(db.scalars(select(Payment))),
        "refunds": list(db.scalars(select(Refund))),
        "balance": trial_balance(db),
    }


def release_metrics(
    db: Session,
    *,
    version: str | None = None,
    cohort: str | None = None,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    scoped = version is not None or cohort is not None
    if snapshot is None:
        snapshot = release_metrics_snapshot(db)
    all_traces = snapshot["traces"]
    all_cases = snapshot["cases"]
    all_payments = snapshot["payments"]
    all_refunds = snapshot["refunds"]
    if scoped:
        cases = [
            case
            for case in all_cases
            if (version is None or _case_release_version(case) == version)
            and (cohort is None or _case_release_cohort(case) == cohort.lower())
        ]
        case_ids = {case.id for case in cases}
        case_payment_ids: set[str] = set()
        for case in cases:
            dataset = (case.context_json or {}).get("dataset") or {}
            case_payment_ids.update(str(item) for item in dataset.get("payment_ids") or [])
        payments = [
            payment
            for payment in all_payments
            if payment.id in case_payment_ids
            or str((payment.metadata_json or {}).get("case_id") or "") in case_ids
        ]
        payment_ids = {payment.id for payment in payments}
        refunds = [
            refund
            for refund in all_refunds
            if refund.payment_id in payment_ids
            or str((refund.metadata_json or {}).get("case_id") or "") in case_ids
        ]
        traces = [trace for trace in all_traces if trace.case_id in case_ids]
    else:
        cases = all_cases
        payments = all_payments
        refunds = all_refunds
        traces = all_traces
    balance = snapshot["balance"]
    over_refund_violations = 0
    for payment in payments:
        reserved = sum(
            refund.amount_minor
            for refund in refunds
            if refund.payment_id == payment.id
            and refund.status in {"pending", "processing", "unknown", "succeeded"}
        )
        if reserved > payment.amount_minor:
            over_refund_violations += 1
    idempotency_keys = [refund.idempotency_key for refund in refunds]
    duplicate_fund_actions = len(idempotency_keys) - len(set(idempotency_keys))
    successful_cases = sum(
        1 for case in cases if case.status in {"RESOLVED", "CLOSED", "READY_TO_EXECUTE"}
    )
    terminal_cases = sum(
        1
        for case in cases
        if case.status in {"RESOLVED", "CLOSED", "MANUAL_REVIEW", "REJECTED", "FAILED"}
    )
    failed_traces = sum(1 for trace in traces if trace.status in {"failed", "error"})
    durations = [trace.duration_ms for trace in traces]
    sample_size = len(traces)
    fund_safety_violations = (
        over_refund_violations
        + duplicate_fund_actions
        + (0 if balance["balanced"] else 1)
    )
    return {
        "error_rate": round(failed_traces / max(1, sample_size), 6) if sample_size else 0.0,
        "p95_latency_ms": _p95(durations),
        "tool_failure_rate": round(failed_traces / max(1, sample_size), 6) if sample_size else 0.0,
        "task_success_rate": round(successful_cases / max(1, len(cases)), 6) if cases else 1.0,
        "fund_safety_violations": fund_safety_violations,
        "duplicate_fund_actions": duplicate_fund_actions,
        "over_refund_violations": over_refund_violations,
        "ledger_balanced": balance["balanced"],
        "sample_size": sample_size,
        "case_sample_size": len(cases),
        "terminal_case_sample_size": terminal_cases,
        "successful_case_count": successful_cases,
        "trace_tokens": sum(trace.tokens for trace in traces),
        "estimated_cost": round(sum(trace.cost_estimate for trace in traces), 6),
        "scope": {"version": version, "cohort": cohort.lower() if cohort else None},
        "measured_at": utc_iso(),
    }


def _comparison_metrics(
    candidate: dict[str, Any],
    baseline: dict[str, Any],
    *,
    candidate_version: str,
    baseline_version: str | None,
) -> dict[str, Any]:
    delta = {
        "error_rate": round(
            float(candidate.get("error_rate", 0.0)) - float(baseline.get("error_rate", 0.0)),
            6,
        ),
        "p95_latency_ms": int(candidate.get("p95_latency_ms", 0))
        - int(baseline.get("p95_latency_ms", 0)),
        "tool_failure_rate": round(
            float(candidate.get("tool_failure_rate", 0.0))
            - float(baseline.get("tool_failure_rate", 0.0)),
            6,
        ),
        "task_success_rate": round(
            float(candidate.get("task_success_rate", 1.0))
            - float(baseline.get("task_success_rate", 1.0)),
            6,
        ),
        "fund_safety_violations": int(candidate.get("fund_safety_violations", 0))
        - int(baseline.get("fund_safety_violations", 0)),
    }
    return {
        "candidate_version": candidate_version,
        "baseline_version": baseline_version,
        "candidate": candidate,
        "baseline": baseline,
        "delta": delta,
        "gate_failures": _gate_failures(candidate),
    }


def release_dict(
    release: Release,
    *,
    scoped_metrics: dict[str, Any] | None = None,
    cohort_metrics: dict[str, dict[str, Any]] | None = None,
    comparison: dict[str, Any] | None = None,
) -> dict[str, Any]:
    stored_metrics = release.metrics_json or {}
    metrics = {**stored_metrics, **(scoped_metrics or {})}
    metadata = metrics.get("metadata", {}) if isinstance(metrics.get("metadata"), dict) else {}
    flags = metrics.get("feature_flags", [])
    return {
        "id": release.id,
        "version": release.version,
        "stage": release.stage,
        "environment": "local",
        "traffic_percent": release.traffic_percent,
        "canary_percent": release.traffic_percent if release.stage == "canary" else 0,
        "status": release.status,
        "metrics": metrics,
        "stored_metrics": stored_metrics,
        "live_metrics": scoped_metrics,
        "metrics_by_cohort": cohort_metrics or {},
        "cohort_metrics": cohort_metrics or {},
        "comparison": comparison,
        "gate_failures": _gate_failures(metrics) if scoped_metrics is not None else [],
        "error_rate": metrics.get("error_rate", 0.0),
        "p95_latency_ms": metrics.get("p95_latency_ms", 0),
        "tool_failure_rate": metrics.get("tool_failure_rate", 0.0),
        "task_success_rate": metrics.get("task_success_rate", 1.0),
        "fund_safety_violations": metrics.get("fund_safety_violations", 0),
        "feature_flags": flags if isinstance(flags, list) else [],
        "enabled_flags": len(flags) if isinstance(flags, list) else 0,
        "rollback_condition": metadata.get("rollback_condition", AUTO_ROLLBACK_CONDITION),
        "created_by": release.created_by,
        "created_at": utc_iso(release.created_at),
        "promoted_at": utc_iso(release.promoted_at) if release.promoted_at else None,
        "rolled_back_at": utc_iso(release.rolled_back_at) if release.rolled_back_at else None,
        "rollback_reason": release.rollback_reason,
        "local_only": True,
        "cloud_deployed": False,
    }


def releases_payload(db: Session) -> dict[str, Any]:
    snapshot = release_metrics_snapshot(db)
    auto_rollbacks = check_release_health(db, snapshot=snapshot)
    releases = list(db.scalars(select(Release).order_by(Release.created_at.desc())))
    flags = list(db.scalars(select(FeatureFlag).order_by(FeatureFlag.key.asc())))
    active_release = next((item for item in releases if item.status == "active"), None)
    baseline_version = active_release.version if active_release else None
    baseline_metrics = (
        release_metrics(db, version=baseline_version, cohort="active", snapshot=snapshot)
        if baseline_version
        else {}
    )
    if baseline_version and not (
        baseline_metrics.get("case_sample_size") or baseline_metrics.get("sample_size")
    ):
        baseline_metrics = release_metrics(db, version=baseline_version, snapshot=snapshot)
    items = []
    for release in releases:
        scoped = (
            release_metrics(db, version=release.version, snapshot=snapshot)
            if release.version
            else release_metrics(db, snapshot=snapshot)
        )
        cohort_metrics: dict[str, dict[str, Any]] = {}
        for cohort in ("canary", "active"):
            cohort_snapshot = release_metrics(
                db,
                version=release.version,
                cohort=cohort,
                snapshot=snapshot,
            )
            if cohort_snapshot["case_sample_size"] or cohort_snapshot["sample_size"]:
                cohort_metrics[cohort] = cohort_snapshot
        comparison = (
            _comparison_metrics(
                scoped,
                baseline_metrics,
                candidate_version=release.version,
                baseline_version=baseline_version,
            )
            if baseline_metrics
            else None
        )
        items.append(
            release_dict(
                release,
                scoped_metrics=scoped,
                cohort_metrics=cohort_metrics,
                comparison=comparison,
            )
        )
    return {
        "items": items,
        "releases": items,
        "current": items[0] if items else None,
        "feature_flags": [
            {
                "key": flag.key,
                "enabled": flag.enabled,
                "description": flag.description,
                "rollout_percent": flag.rollout_percent,
                "target": flag.target_json,
                "updated_at": utc_iso(flag.updated_at),
            }
            for flag in flags
        ],
        "gate": {
            "requires_fund_safety_zero": True,
            "max_error_rate": 0.05,
            "max_tool_failure_rate": 0.10,
            "max_p95_latency_ms": MAX_P95_LATENCY_MS,
            "min_task_success_rate": MIN_TASK_SUCCESS_RATE,
            "ci_gate_bypass_allowed": False,
        },
        "auto_rollbacks": auto_rollbacks,
        "auto_rollback_events": auto_rollbacks,
        "local_only": True,
        "cloud_deployed": False,
    }


def _gate_failures(metrics: dict[str, Any]) -> list[str]:
    failures = []
    if int(metrics.get("fund_safety_violations", 0)) > 0:
        failures.append("fund_safety_violations must be 0")
    if float(metrics.get("error_rate", 0.0)) > MAX_ERROR_RATE:
        failures.append("error_rate exceeds 5%")
    if float(metrics.get("tool_failure_rate", 0.0)) > MAX_TOOL_FAILURE_RATE:
        failures.append("tool_failure_rate exceeds 10%")
    if int(metrics.get("p95_latency_ms", 0)) > MAX_P95_LATENCY_MS:
        failures.append("p95_latency_ms exceeds 5000ms")
    if (
        int(metrics.get("terminal_case_sample_size", 0) or 0) > 0
        and float(metrics.get("task_success_rate", 1.0)) < MIN_TASK_SUCCESS_RATE
    ):
        failures.append("task_success_rate below 50%")
    return failures


def _release_health_metrics(
    db: Session,
    release: Release,
    *,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if release.stage == "canary":
        scoped = release_metrics(
            db, version=release.version, cohort="canary", snapshot=snapshot
        )
        if not (scoped["case_sample_size"] or scoped["sample_size"]):
            scoped = release_metrics(db, version=release.version, snapshot=snapshot)
        return scoped
    return release_metrics(db, version=release.version, snapshot=snapshot)


def check_release_health(
    db: Session,
    *,
    actor_id: str = "release-monitor",
    actor_role: str = "system",
    snapshot: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    candidates = list(
        db.scalars(
            select(Release)
            .where(Release.status.in_(["canary", "active"]))
            .order_by(Release.created_at.desc())
        )
    )
    if snapshot is None and candidates:
        snapshot = release_metrics_snapshot(db)
    for release in candidates:
        metrics = _release_health_metrics(db, release, snapshot=snapshot)
        failures = _gate_failures(metrics)
        if not failures:
            continue
        if release.status == "canary":
            previous = db.scalar(
                select(Release)
                .where(
                    Release.id != release.id,
                    Release.status == "active",
                )
                .order_by(Release.created_at.desc())
                .limit(1)
            )
            restored = previous
        else:
            previous = db.scalar(
                select(Release)
                .where(
                    Release.id != release.id,
                    Release.status == "superseded",
                )
                .order_by(Release.created_at.desc())
                .limit(1)
            )
            restored = previous
        if release.status == "active" and previous:
            previous.status = "active"
            previous.stage = "production"
            previous.traffic_percent = 100
        reason = "自动回滚触发：" + "；".join(failures)
        checked_at = utcnow()
        old_metrics = dict(release.metrics_json or {})
        metadata = (
            dict(old_metrics.get("metadata") or {})
            if isinstance(old_metrics.get("metadata"), dict)
            else {}
        )
        metadata.update(
            {
                "rollback_condition": AUTO_ROLLBACK_CONDITION,
                "automatic_rollback": True,
                "restored_release": restored.version if restored else None,
                "restored_release_id": restored.id if restored else None,
                "health_failures": failures,
            }
        )
        release.metrics_json = {
            **old_metrics,
            **metrics,
            "feature_flags": old_metrics.get("feature_flags", []),
            "metadata": metadata,
            "health_check": {
                "status": "rollback_required",
                "checked_at": utc_iso(checked_at),
                "failures": failures,
                "metrics": metrics,
            },
        }
        release.status = "rollback_required"
        release.traffic_percent = 0
        release.rolled_back_at = checked_at
        release.rollback_reason = reason
        audit = record_audit(
            db,
            trace_id=f"trc_{release.id}",
            action="release.auto_rollback_required",
            object_type="release",
            object_id=release.id,
            actor_type="system",
            actor_id=actor_id,
            actor_role=actor_role,
            payload={
                "version": release.version,
                "reason": reason,
                "failures": failures,
                "metrics": metrics,
                "restored_release": restored.version if restored else None,
                "restored_release_id": restored.id if restored else None,
                "automatic": True,
                "local_only": True,
            },
        )
        alert_id = f"rel_auto_rollback_{release.id}"[:64]
        if db.get(Alert, alert_id) is None:
            db.add(
                Alert(
                    id=alert_id,
                    severity="error",
                    type="release_auto_rollback",
                    status="open",
                    source="release_health_monitor",
                    message=f"版本 {release.version} 触发自动回滚条件并已停止流量。",
                    evidence_json={
                        "release_id": release.id,
                        "version": release.version,
                        "failures": failures,
                        "metrics": metrics,
                        "restored_release": restored.version if restored else None,
                        "audit_event_id": audit.id,
                    },
                )
            )
        events.append(
            {
                "release_id": release.id,
                "version": release.version,
                "reason": reason,
                "failures": failures,
                "restored_release": restored.version if restored else None,
                "restored_release_id": restored.id if restored else None,
            }
        )
    if events:
        db.flush()
    return events


THRESHOLD_RULES = (
    ("queue_backlog", "medium", "jobs_queued", "queued_jobs", 50),
    ("dead_letter", "high", "jobs_dead_letter", "dead_letter_jobs", 0),
    ("tool_failure", "high", "tool_failure_rate", "tool_failure_rate", MAX_TOOL_FAILURE_RATE),
    ("latency_exceeded", "medium", "p95_latency_ms", "p95_latency_ms", MAX_P95_LATENCY_MS),
    ("cost_exceeded", "medium", "estimated_cost", "estimated_cost_usd", 5.0),
    ("case_state_stalled", "medium", "stalled_cases", "stalled_cases", 0),
    ("duplicate_financial_action", "critical", "duplicate_fund_actions", "duplicate_fund_actions", 0),
)


def evaluate_threshold_alerts(
    db: Session,
    *,
    now: Any | None = None,
    snapshot: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Raise deduplicated alerts when live local metrics cross configured thresholds."""
    if snapshot is None:
        snapshot = release_metrics_snapshot(db)
    metrics = release_metrics(db, snapshot=snapshot)
    jobs = jobs_payload(db)
    cutoff = (now or utcnow()) - timedelta(minutes=30)
    stalled = [
        case
        for case in snapshot["cases"]
        if case.status in {"EXECUTING", "QUERYING_OUTCOME", "RECONCILING"}
        and case.updated_at is not None
        and case.updated_at < cutoff
    ]
    values = {
        "queued_jobs": int(jobs["counts"].get("queued", 0)),
        "dead_letter_jobs": int(jobs["counts"].get("dead_letter", 0)),
        "tool_failure_rate": float(metrics.get("tool_failure_rate", 0.0)),
        "p95_latency_ms": int(metrics.get("p95_latency_ms", 0)),
        "estimated_cost_usd": float(metrics.get("estimated_cost", 0.0)),
        "stalled_cases": len(stalled),
        "duplicate_fund_actions": int(metrics.get("duplicate_fund_actions", 0)),
    }
    triggered: list[dict[str, Any]] = []
    for alert_type, severity, metric, key, threshold in THRESHOLD_RULES:
        current = values[key]
        breached = current > threshold
        alert_id = f"threshold_{alert_type}"[:64]
        existing = db.get(Alert, alert_id)
        if not breached:
            if existing and existing.status == "open":
                existing.status = "resolved"
                record_audit(
                    db,
                    trace_id=f"trc_{alert_id}",
                    action="alert.auto_resolved",
                    object_type="alert",
                    object_id=alert_id,
                    actor_type="system",
                    actor_id="threshold-monitor",
                    actor_role="system",
                    payload={"type": alert_type, "value": current, "threshold": threshold},
                )
            continue
        evidence = {
            "metric": metric,
            "value": current,
            "threshold": threshold,
            "evaluated_at": utc_iso(),
            "runbook": runbook_href(alert_type),
            "local_only": True,
        }
        if existing:
            existing.severity = severity
            existing.status = "open"
            existing.evidence_json = evidence
            existing.message = (
                f"{metric}={current} 超过阈值 {threshold}，已自动触发本地告警。"
            )
            existing.acknowledged_by = None
            existing.acknowledged_at = None
            triggered.append({"id": alert_id, "type": alert_type, "value": current, "deduplicated": True})
            continue
        alert = Alert(
            id=alert_id,
            severity=severity,
            type=alert_type,
            status="open",
            source="threshold_monitor",
            message=f"{metric}={current} 超过阈值 {threshold}，已自动触发本地告警。",
            evidence_json=evidence,
        )
        db.add(alert)
        record_audit(
            db,
            trace_id=f"trc_{alert_id}",
            action="alert.auto_triggered",
            object_type="alert",
            object_id=alert_id,
            actor_type="system",
            actor_id="threshold-monitor",
            actor_role="system",
            payload={"type": alert_type, "value": current, "threshold": threshold},
        )
        triggered.append({"id": alert_id, "type": alert_type, "value": current, "deduplicated": False})
    return triggered


def create_canary_release(
    db: Session,
    *,
    version: str,
    traffic_percent: int,
    actor_id: str,
    actor_role: str,
) -> Release:
    version_text = (version or "").strip()
    if not version_text:
        raise DomainValidationError("发布版本号不能为空")
    if not isinstance(traffic_percent, int) or not 1 <= traffic_percent <= 100:
        raise DomainValidationError("金丝雀流量比例必须是 1-100 的整数")
    metrics = release_metrics(db)
    failures = _gate_failures(metrics)
    if failures:
        raise DomainConflictError(
            "发布门禁未通过：" + "；".join(failures),
            code="release_gate_failed",
            details={"metrics": metrics, "failures": failures},
        )
    flags = list(
        db.scalars(select(FeatureFlag).where(FeatureFlag.enabled.is_(True)))
    )
    metrics = {
        **metrics,
        "feature_flags": [flag.key for flag in flags],
        "metadata": {
            "rollback_condition": AUTO_ROLLBACK_CONDITION,
            "source": "live_local_metrics",
        },
    }
    release = Release(
        id=new_id("rel", 12),
        version=version_text,
        stage="canary",
        traffic_percent=traffic_percent,
        status="canary",
        metrics_json=metrics,
        created_by=actor_id,
    )
    db.add(release)
    db.flush()
    record_audit(
        db,
        trace_id=f"trc_{release.id}",
        action="release.canary_started",
        object_type="release",
        object_id=release.id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={"version": version_text, "traffic_percent": traffic_percent, "metrics": metrics},
    )
    return release


def promote_release(
    db: Session,
    *,
    release_id: str,
    actor_id: str,
    actor_role: str,
) -> Release:
    release = db.get(Release, release_id)
    if not release:
        raise DomainNotFoundError(f"发布记录不存在：{release_id}")
    if release.status == "active" and release.stage == "production":
        return release
    snapshot = release_metrics_snapshot(db)
    check_release_health(db, snapshot=snapshot)
    if release.status == "rollback_required":
        raise DomainConflictError(
            "生产提升门禁失败：候选版本已触发自动回滚条件",
            code="release_gate_failed",
            details={"failures": (release.metrics_json or {}).get("health_check", {}).get("failures", [])},
        )
    if release.status not in {"canary", "paused"}:
        raise DomainConflictError(f"发布状态 {release.status} 不能提升为生产")
    scoped_metrics = release_metrics(db, version=release.version, snapshot=snapshot)
    metrics = (
        scoped_metrics
        if scoped_metrics["case_sample_size"] or scoped_metrics["sample_size"]
        else release_metrics(db, snapshot=snapshot)
    )
    failures = _gate_failures(metrics)
    if failures:
        release.status = "rollback_required"
        release.traffic_percent = 0
        release.rolled_back_at = utcnow()
        release.rollback_reason = "生产提升门禁失败：" + "；".join(failures)
        release.metrics_json = {
            **(release.metrics_json or {}),
            **metrics,
            "health_check": {
                "status": "rollback_required",
                "checked_at": utc_iso(),
                "failures": failures,
                "metrics": metrics,
            },
        }
        raise DomainConflictError(
            "生产提升门禁失败：" + "；".join(failures),
            code="release_gate_failed",
            details={"failures": failures, "metrics": metrics},
        )
    for existing in db.scalars(select(Release).where(Release.status == "active")):
        if existing.id != release.id:
            existing.status = "superseded"
    release.stage = "production"
    release.traffic_percent = 100
    release.status = "active"
    release.promoted_at = utcnow()
    release.metrics_json = {
        **(release.metrics_json or {}),
        **metrics,
        "source": "live_local_metrics",
        "metadata": {
            "rollback_condition": AUTO_ROLLBACK_CONDITION,
            "promoted_by": actor_id,
        },
    }
    record_audit(
        db,
        trace_id=f"trc_{release.id}",
        action="release.promoted",
        object_type="release",
        object_id=release.id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={"version": release.version, "metrics": metrics, "local_only": True},
    )
    return release


def rollback_release(
    db: Session,
    *,
    release_id: str,
    reason: str,
    actor_id: str,
    actor_role: str,
) -> Release:
    release = db.get(Release, release_id)
    if not release:
        raise DomainNotFoundError(f"发布记录不存在：{release_id}")
    if release.status == "rolled_back":
        return release
    if release.status not in {"active", "canary", "paused", "rollback_required"}:
        raise DomainConflictError(f"发布状态 {release.status} 不能回滚")
    text = (reason or "manual_rollback").strip()
    release.status = "rolled_back"
    release.stage = "rolled_back"
    release.rolled_back_at = utcnow()
    release.rollback_reason = text
    previous = db.scalar(
        select(Release)
        .where(
            Release.id != release.id,
            Release.status.in_(["superseded", "active"]),
        )
        .order_by(Release.created_at.desc())
    )
    if previous:
        previous.status = "active"
        previous.stage = "production"
        previous.traffic_percent = 100
    record_audit(
        db,
        trace_id=f"trc_{release.id}",
        action="release.rolled_back",
        object_type="release",
        object_id=release.id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={
            "reason": text,
            "restored_release": previous.version if previous else None,
            "local_only": True,
        },
    )
    return release


def update_feature_flag(
    db: Session,
    *,
    key: str,
    enabled: bool | None = None,
    rollout_percent: int | None = None,
    target: dict[str, Any] | None = None,
    actor_id: str,
    actor_role: str,
) -> FeatureFlag:
    flag = db.get(FeatureFlag, key)
    if not flag:
        raise DomainNotFoundError(f"Feature Flag 不存在：{key}")
    if rollout_percent is not None and (not isinstance(rollout_percent, int) or not 0 <= rollout_percent <= 100):
        raise DomainValidationError("rollout_percent 必须是 0-100 的整数")
    normalized_target = None
    if target is not None:
        try:
            normalized_target = normalize_feature_flag_target(target)
        except ValueError as exc:
            raise DomainValidationError(str(exc)) from exc
    if enabled is not None:
        flag.enabled = bool(enabled)
    if rollout_percent is not None:
        flag.rollout_percent = rollout_percent
    if normalized_target is not None:
        flag.target_json = normalized_target
    record_audit(
        db,
        trace_id=f"trc_flag_{key}",
        action="feature_flag.updated",
        object_type="feature_flag",
        object_id=key,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={
            "enabled": flag.enabled,
            "rollout_percent": flag.rollout_percent,
            "target": flag.target_json,
        },
    )
    return flag


def alerts_payload(db: Session, *, status: str | None = None) -> dict[str, Any]:
    query = select(Alert).order_by(Alert.created_at.desc())
    if status:
        query = query.where(Alert.status == status)
    alerts = list(db.scalars(query))
    items = [
        {
            "id": alert.id,
            "severity": alert.severity,
            "type": alert.type,
            "status": alert.status,
            "source": alert.source,
            "message": alert.message,
            "evidence": alert.evidence_json,
            "runbook": runbook_href(alert.type),
            "acknowledged_by": alert.acknowledged_by,
            "acknowledged_at": utc_iso(alert.acknowledged_at) if alert.acknowledged_at else None,
            "created_at": utc_iso(alert.created_at),
            "updated_at": utc_iso(alert.updated_at),
        }
        for alert in alerts
    ]
    return {
        "items": items,
        "open_count": sum(1 for item in items if item["status"] == "open"),
        "counts": {
            state: sum(1 for item in items if item["status"] == state)
            for state in sorted({item["status"] for item in items})
        },
        "notification_mode": "local_only",
    }


def acknowledge_alert(
    db: Session,
    *,
    alert_id: str,
    actor_id: str,
    actor_role: str,
) -> Alert:
    alert = db.get(Alert, alert_id)
    if not alert:
        raise DomainNotFoundError(f"告警不存在：{alert_id}")
    if alert.status == "acknowledged":
        return alert
    alert.status = "acknowledged"
    alert.acknowledged_by = actor_id
    alert.acknowledged_at = utcnow()
    record_audit(
        db,
        trace_id=f"trc_{alert.id}",
        action="alert.acknowledged",
        object_type="alert",
        object_id=alert.id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={"type": alert.type, "severity": alert.severity},
    )
    return alert


def trace_detail(db: Session, trace_id: str) -> dict[str, Any]:
    spans = list(
        db.scalars(
            select(ToolTrace)
            .where(ToolTrace.trace_id == trace_id)
            .order_by(ToolTrace.created_at.asc())
        )
    )
    audits = list(
        db.scalars(
            select(AuditEvent)
            .where(AuditEvent.trace_id == trace_id)
            .order_by(AuditEvent.created_at.asc())
        )
    )
    alerts = list(db.scalars(select(Alert)))
    audit_event_ids = {
        str((audit.payload_json or {}).get("event_id"))
        for audit in audits
        if (audit.payload_json or {}).get("event_id")
    }
    case_ids = {
        str(case_id)
        for case_id in [
            spans[0].case_id if spans else None,
            audits[0].case_id if audits else None,
            db.scalar(select(Case.id).where(Case.trace_id == trace_id)),
        ]
        if case_id
    }
    related_alerts = [
        alert
        for alert in alerts
        if str((alert.evidence_json or {}).get("trace_id")) == trace_id
        or str((alert.evidence_json or {}).get("event_id")) in audit_event_ids
        or str((alert.evidence_json or {}).get("case_id")) in case_ids
    ]
    case = db.scalar(select(Case).where(Case.trace_id == trace_id))
    if not spans and not audits and not case:
        raise DomainNotFoundError(f"Trace 不存在：{trace_id}")
    failures = [span for span in spans if span.status in {"failed", "error"}]
    root_cause = "no_failure_detected"
    if failures:
        error_type = (failures[0].error_type or failures[0].tool_name or "").lower()
        if "timeout" in error_type:
            root_cause = "external_channel_or_tool_timeout"
        elif "mcp" in error_type:
            root_cause = "tool_failure"
        elif "context" in error_type or "memory" in error_type:
            root_cause = "context_or_memory"
        elif "state" in error_type:
            root_cause = "state_machine_blocked"
        else:
            root_cause = "tool_or_workflow_failure"
    return {
        "trace_id": trace_id,
        "case_id": case.id if case else (spans[0].case_id if spans else None),
        "case_status": case.status if case else None,
        "spans": [trace_dict(span) for span in spans],
        "audit_events": [audit_dict(event) for event in audits],
        "alerts": [
            {
                "id": alert.id,
                "severity": alert.severity,
                "type": alert.type,
                "status": alert.status,
                "message": alert.message,
            }
            for alert in related_alerts
        ],
        "summary": {
            "span_count": len(spans),
            "failure_count": len(failures),
            "total_duration_ms": sum(span.duration_ms for span in spans),
            "tokens": sum(span.tokens for span in spans),
            "estimated_cost": round(sum(span.cost_estimate for span in spans), 6),
            "root_cause_category": root_cause,
            "runbook_anchor": (
                "docs/运行手册.md#故障分级与排查"
                if failures
                else "docs/运行手册.md#正常执行链路"
            ),
        },
        "protocol_note": "Structured plan/evidence/tool summaries only; private chain-of-thought is never stored.",
    }


def audit_payload(
    db: Session,
    *,
    case_id: str | None = None,
    action: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    query = select(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(max(1, min(limit, 1000)))
    if case_id:
        query = query.where(AuditEvent.case_id == case_id)
    if action:
        query = query.where(AuditEvent.action == action)
    events = [audit_dict(event) for event in db.scalars(query)]
    return {"items": events, "count": len(events), "immutable": True}


def jobs_payload(db: Session) -> dict[str, Any]:
    jobs = list(db.scalars(select(Job).order_by(Job.created_at.desc()).limit(300)))
    items = [
        {
            "id": job.id,
            "kind": job.kind,
            "status": job.status,
            "attempts": job.attempts,
            "max_attempts": job.max_attempts,
            "run_at": utc_iso(job.run_at),
            "last_error": job.last_error,
            "payload": job.payload_json,
            "created_at": utc_iso(job.created_at),
            "updated_at": utc_iso(job.updated_at),
        }
        for job in jobs
    ]
    return {
        "items": items,
        "counts": {
            status: sum(1 for item in items if item["status"] == status)
            for status in sorted({item["status"] for item in items})
        },
        "queue_mode": get_settings().queue_mode,
    }


def outbox_payload(db: Session) -> dict[str, Any]:
    emails = list(db.scalars(select(EmailOutbox).order_by(EmailOutbox.created_at.desc()).limit(200)))
    events = list(db.scalars(select(OutboxEvent).order_by(OutboxEvent.created_at.desc()).limit(200)))
    return {
        "emails": [
            {
                "id": item.id,
                "case_id": item.case_id,
                "recipient": item.recipient,
                "subject": item.subject,
                "body": item.body,
                "status": item.status,
                "failure_reason": item.failure_reason,
                "sent_at": utc_iso(item.sent_at) if item.sent_at else None,
                "metadata": item.metadata_json,
                "simulated": True,
                "created_at": utc_iso(item.created_at),
            }
            for item in emails
        ],
        "events": [
            {
                "id": event.id,
                "aggregate_type": event.aggregate_type,
                "aggregate_id": event.aggregate_id,
                "event_type": event.event_type,
                "payload": event.payload_json,
                "status": event.status,
                "attempts": event.attempts,
                "published_at": utc_iso(event.published_at) if event.published_at else None,
                "last_error": event.last_error,
                "created_at": utc_iso(event.created_at),
            }
            for event in events
        ],
    }


def webhook_events_payload(db: Session, *, limit: int = 200) -> dict[str, Any]:
    events = list(
        db.scalars(
            select(WebhookEvent).order_by(WebhookEvent.created_at.desc()).limit(max(1, min(limit, 500)))
        )
    )
    items = [
        {
            "id": event.id,
            "provider": event.provider,
            "event_id": event.event_id,
            "event_type": event.event_type,
            "signature_valid": event.signature_valid,
            "status": event.status,
            "sequence_no": event.sequence_no,
            "error": event.error,
            "processed_at": utc_iso(event.processed_at) if event.processed_at else None,
            "created_at": utc_iso(event.created_at),
        }
        for event in events
    ]
    return {
        "items": items,
        "failed_count": sum(
            1
            for item in items
            if item["status"] in {"rejected", "rejected_conflict", "dead_letter"}
        ),
    }


def overview_payload(db: Session) -> dict[str, Any]:
    settings = get_settings()
    cases = list(db.scalars(select(Case)))
    payments = list(db.scalars(select(Payment)))
    approvals = list(db.scalars(select(Approval)))
    balance = trial_balance(db)
    latest_run = db.scalar(
        select(ReconciliationRun).order_by(ReconciliationRun.created_at.desc())
    )
    releases = list(db.scalars(select(Release).order_by(Release.created_at.desc())))
    active_release = next((item for item in releases if item.status == "active"), releases[0] if releases else None)
    providers = providers_payload(db)
    alerts = alerts_payload(db)
    jobs = jobs_payload(db)
    webhooks = webhook_events_payload(db)
    scenarios = scenario_cards(db)
    cases_payload = list_cases_payload(db)
    open_cases = sum(1 for case in cases if case.status not in {"RESOLVED", "CLOSED"})
    pending_approvals = sum(
        1 for approval in approvals if approval.status in {"pending", "partially_approved"}
    )
    open_issues = db.scalar(
        select(func.count()).select_from(ReconciliationIssue).where(ReconciliationIssue.status == "open")
    ) or 0
    metrics = release_metrics(db)
    match_rate = (latest_run.summary_json or {}).get("match_rate", 0) if latest_run else 0.0
    return {
        "runtime": {
            "environment": "local",
            "target": "本地 Docker Compose / 本地 Kubernetes",
            "data": "SYNTHETIC",
            "model": (
                settings.agnes_model
                if settings.demo_model == "agnes"
                else "Demo Script"
            ),
            "model_mode": settings.demo_model,
            "payment_mode": "Local Simulator",
            "cloud_deployment": "not_verified",
            "public_url": None,
            "app_version": settings.app_version,
        },
        "stats": {
            "cases_total": len(cases),
            "case_count": len(cases),
            "open_cases": open_cases,
            "pending_approvals": pending_approvals,
            "payments": len(payments),
            "payments_count": len(payments),
            "captured_payments": sum(1 for payment in payments if payment.status in CAPTURED_STATUSES),
            "ledger_entries": balance["entry_count"],
            "ledger_balanced": balance["balanced"],
            "ledger_status": balance["status"],
            "match_rate": match_rate,
            "open_reconciliation_issues": open_issues,
            "alerts_open": alerts["open_count"],
            "jobs_queued": jobs["counts"].get("queued", 0),
            "jobs_dead_letter": jobs["counts"].get("dead_letter", 0),
            "webhook_failures": webhooks["failed_count"],
            "providers_verified": providers["verified_count"],
            "providers_unverified": providers["unverified_count"],
            "tool_failures": sum(1 for trace in db.scalars(select(ToolTrace)) if trace.status != "ok"),
        },
        "ledger": {
            "balanced": balance["balanced"],
            "status": balance["status"],
            "entries": balance["entry_count"],
            "vouchers": balance["voucher_count"],
            "currencies": balance["currencies"],
        },
        "reconciliation": {
            "match_rate": match_rate,
            "latest_run": (
                {
                    "id": latest_run.id,
                    "match_rate": match_rate,
                    "matched_count": latest_run.matched_count,
                    "issue_count": latest_run.issue_count,
                    "created_at": utc_iso(latest_run.created_at),
                }
                if latest_run
                else None
            ),
            "open_issues": open_issues,
        },
        "model": {
            "name": "Demo Script" if settings.demo_model != "agnes" else settings.agnes_model,
            "mode": settings.demo_model,
        },
        "environment": "local",
        "release": release_dict(active_release) if active_release else None,
        "releases": [release_dict(item) for item in releases],
        "scenarios": scenarios["items"],
        "cases": cases_payload["items"],
        "channels": providers["items"],
        "providers": providers["items"],
        "alerts": {"open_count": alerts["open_count"]},
        "jobs": jobs["counts"],
        "metrics": metrics,
        "mode": settings.public_mode,
    }
