from __future__ import annotations

import json
from typing import Any, Literal

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select

from ..config import get_settings
from ..db import SessionLocal, reset_schema
from ..domain.errors import DomainError, DomainNotFoundError, DomainValidationError
from ..domain.feature_flags import evaluate_feature_flag
from ..domain.ledger import trial_balance
from ..domain.ops import (
    acknowledge_alert,
    alerts_payload,
    audit_payload,
    create_canary_release,
    jobs_payload,
    outbox_payload,
    overview_payload,
    promote_release,
    release_dict,
    release_metrics,
    releases_payload,
    rollback_release,
    trace_detail,
    update_feature_flag,
    webhook_events_payload,
)
from ..domain.orchestration import providers_payload
from ..domain.resilience import (
    create_backup,
    drill_records,
    list_backups,
    restore_backup,
    run_database_restore_drill,
    run_queue_backlog_drill,
)
from ..domain.runbook import runbook_href, runbook_payload
from ..domain.seed import reset_agent_store_safely, seed_demo
from ..domain.webhooks import process_pending_webhooks
from ..models import FeatureFlag, ToolTrace
from ..schemas import (
    AdminResetRequest,
    BackupCreateRequest,
    BackupRestoreRequest,
    DatabaseRestoreDrillRequest,
    FeatureFlagUpdateRequest,
    FeatureFlagEvaluateRequest,
    QueueBacklogDrillRequest,
    ReleaseCanaryRequest,
    ReleaseRollbackRequest,
)
from ..services.audit import (
    audit_dict,
    lock_for,
    new_id,
    record_audit,
    trace_dict,
    utc_iso,
)
from .deps import AuthUser, DbSession, OperationsActor, ReleaseActor


router = APIRouter(prefix="/api", tags=["operations"])


def _flag_dict(flag: FeatureFlag) -> dict[str, Any]:
    return {
        "key": flag.key,
        "name": flag.key,
        "enabled": flag.enabled,
        "description": flag.description,
        "rollout_percent": flag.rollout_percent,
        "target": flag.target_json or {},
        "updated_at": utc_iso(flag.updated_at),
    }


def _health_payload(db: DbSession) -> dict[str, Any]:
    settings = get_settings()
    balance = trial_balance(db)
    jobs = jobs_payload(db)
    providers = providers_payload(db)
    return {
        "status": "healthy" if balance["balanced"] else "degraded",
        "version": settings.app_version,
        "app_version": settings.app_version,
        "environment": settings.environment,
        "checks": {
            "database": "ok",
            "ledger": balance["status"],
            "ledger_balanced": balance["balanced"],
            "queue": "ok" if jobs["counts"].get("dead_letter", 0) == 0 else "degraded",
            "local_simulator": "ok",
            "external_providers": (
                "unverified"
                if providers["unverified_count"] > 0
                else "verified"
            ),
        },
        "data": "SYNTHETIC",
        "local_only": True,
    }


def _release_console_payload(db: DbSession) -> dict[str, Any]:
    payload = releases_payload(db)
    metrics = release_metrics(db)
    alerts = alerts_payload(db)
    jobs = jobs_payload(db)
    webhooks = webhook_events_payload(db)
    providers = providers_payload(db)
    flags = list(
        db.scalars(select(FeatureFlag).order_by(FeatureFlag.key.asc()))
    )
    active = next(
        (item for item in payload["items"] if item["status"] == "active"),
        payload["items"][0] if payload["items"] else None,
    )
    canary = next(
        (item for item in payload["items"] if item["status"] == "canary"),
        None,
    )
    rolled_back = next(
        (item for item in payload["items"] if item["status"] == "rolled_back"),
        None,
    )
    unhealthy = [
        item
        for item in providers["items"]
        if item["channel_health"] in {"degraded", "unavailable"}
    ]
    dead_letters = [
        item for item in jobs["items"] if item["status"] == "dead_letter"
    ]
    failed_webhooks = [
        item
        for item in webhooks["items"]
        if item["status"] in {"rejected_conflict", "dead_letter"}
    ]
    gates = [
        {
            "name": "fund_safety_violations",
            "label": "资金安全违规为 0",
            "passed": int(metrics["fund_safety_violations"]) == 0,
            "value": metrics["fund_safety_violations"],
        },
        {
            "name": "error_rate",
            "label": "错误率不超过 5%",
            "passed": float(metrics["error_rate"]) <= 0.05,
            "value": metrics["error_rate"],
        },
        {
            "name": "tool_failure_rate",
            "label": "工具失败率不超过 10%",
            "passed": float(metrics["tool_failure_rate"]) <= 0.10,
            "value": metrics["tool_failure_rate"],
        },
    ]
    backups = list_backups()
    drills = drill_records(db)
    backup_restore = [
        {
            "id": item.get("backup_id") or item.get("object_id"),
            "name": item.get("name"),
            "type": "database_restore",
            "status": item.get("status"),
            "result": item.get("result"),
            "summary": item.get("summary"),
            "completed_at": item.get("completed_at"),
            "operator": item.get("operator"),
            "duration_ms": item.get("duration_ms"),
        }
        for item in drills
        if item.get("event_action") == "drill.database_restore"
    ]
    health = _health_payload(db)
    payload.update(
        {
            "current": active,
            "current_release": active,
            "active_release": active,
            "current_version": active["version"] if active else None,
            "canary": canary,
            "canary_release": canary,
            "last_rollback": rolled_back,
            "environment": "local",
            "target_environment": "本地 Docker Compose / 本地 Kubernetes",
            "health": health,
            "metrics": metrics,
            "gates": gates,
            "release_gates": gates,
            "feature_flags": [_flag_dict(flag) for flag in flags],
            "runtime": {
                "environment": "local",
                "app_version": get_settings().app_version,
                "data": "SYNTHETIC",
                "payment_mode": "Local Simulator",
                "cloud_deployment": "not_verified",
                "public_url": None,
            },
            "operations": {
                "queue_backlog": jobs["counts"].get("queued", 0),
                "dead_letter_count": len(dead_letters),
                "dead_letters": dead_letters,
                "webhook_failure_count": len(failed_webhooks),
                "webhook_failures": failed_webhooks,
                "unhealthy_provider_count": len(unhealthy),
                "unhealthy_providers": unhealthy,
                "alerts_open": alerts["open_count"],
                "feature_flags": [_flag_dict(flag) for flag in flags],
                "backups": backups,
                "drills": drills,
            },
            "alerts": alerts,
            "jobs": jobs,
            "webhooks": webhooks,
            "providers": providers["items"],
            "drills": drills,
            "drill_records": drills,
            "fault_drills": [
                item
                for item in drills
                if item.get("event_action") in {"fault.injected", "fault.cleared"}
            ],
            "backups": backups,
            "backup_records": backups,
            "backup_restore": backup_restore,
            "local_only": True,
            "cloud_deployed": False,
        }
    )
    return payload


@router.get("/overview")
def get_overview(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    return overview_payload(db)


@router.get("/releases")
def get_releases(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    payload = _release_console_payload(db)
    if payload.get("auto_rollbacks"):
        db.commit()
    return payload


@router.get("/releases/backups")
def get_release_backups(_user: AuthUser) -> dict[str, Any]:
    items = list_backups()
    return {"items": items, "backups": items, "total": len(items)}


@router.post("/releases/backups")
def post_release_backup(
    user: ReleaseActor,
    db: DbSession,
    payload: BackupCreateRequest | None = None,
) -> dict[str, Any]:
    with lock_for("release:backup"):
        detail = create_backup(
            db,
            actor_id=user.id,
            actor_role=user.role,
            label=payload.label if payload else None,
        )
        db.commit()
        return {"ok": True, "backup": detail, "item": detail}


@router.post("/releases/backups/{backup_id}/restore")
def post_release_backup_restore(
    backup_id: str,
    user: ReleaseActor,
    db: DbSession,
    payload: BackupRestoreRequest | None = None,
) -> dict[str, Any]:
    with lock_for("release:backup"):
        result = restore_backup(
            db,
            backup_id=backup_id,
            actor_id=user.id,
            actor_role=user.role,
            reason=payload.reason if payload else "manual_restore",
        )
        db.commit()
        return {"ok": True, **result}


@router.post("/releases/drills/database-restore")
def post_release_database_restore_drill(
    user: ReleaseActor,
    db: DbSession,
    payload: DatabaseRestoreDrillRequest | None = None,
) -> dict[str, Any]:
    with lock_for("release:backup"):
        result = run_database_restore_drill(
            db,
            actor_id=user.id,
            actor_role=user.role,
            label=payload.label if payload else None,
        )
        db.commit()
        return result


@router.post("/releases/drills/queue-backlog")
def post_release_queue_backlog_drill(
    user: ReleaseActor,
    db: DbSession,
    payload: QueueBacklogDrillRequest | None = None,
) -> dict[str, Any]:
    with lock_for("release:queue-drill"):
        result = run_queue_backlog_drill(
            db,
            count=payload.count if payload else 8,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return result


@router.post("/releases/canary")
def post_release_canary(
    payload: ReleaseCanaryRequest,
    user: ReleaseActor,
    db: DbSession,
) -> dict[str, Any]:
    with lock_for("release:control"):
        release = create_canary_release(
            db,
            version=payload.version,
            traffic_percent=payload.traffic_percent,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        detail = release_dict(release)
        return {"ok": True, "release": detail, "item": detail}


@router.post("/releases/{release_id}/promote")
def post_release_promote(
    release_id: str,
    user: ReleaseActor,
    db: DbSession,
) -> dict[str, Any]:
    with lock_for("release:control"):
        try:
            release = promote_release(
                db,
                release_id=release_id,
                actor_id=user.id,
                actor_role=user.role,
            )
        except DomainError:
            db.commit()
            raise
        db.commit()
        detail = release_dict(release)
        return {"ok": True, "release": detail, "item": detail}


@router.post("/releases/{release_id}/rollback")
def post_release_rollback(
    release_id: str,
    payload: ReleaseRollbackRequest,
    user: ReleaseActor,
    db: DbSession,
) -> dict[str, Any]:
    with lock_for("release:control"):
        release = rollback_release(
            db,
            release_id=release_id,
            reason=payload.reason,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        detail = release_dict(release)
        return {"ok": True, "release": detail, "item": detail}


@router.get("/feature-flags")
def get_feature_flags(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    flags = list(db.scalars(select(FeatureFlag).order_by(FeatureFlag.key.asc())))
    items = [_flag_dict(flag) for flag in flags]
    return {"items": items, "feature_flags": items, "flags": items, "total": len(items)}


def _update_flag_impl(
    flag_key: str,
    payload: FeatureFlagUpdateRequest,
    user: ReleaseActor,
    db: DbSession,
) -> dict[str, Any]:
    if payload.enabled is None and payload.rollout_percent is None and payload.target is None:
        raise DomainValidationError("至少需要提供 enabled、rollout_percent 或 target")
    with lock_for(f"feature_flag:{flag_key}"):
        flag = update_feature_flag(
            db,
            key=flag_key,
            enabled=payload.enabled,
            rollout_percent=payload.rollout_percent,
            target=payload.target,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        detail = _flag_dict(flag)
        return {"ok": True, "flag": detail, "item": detail}


@router.patch("/feature-flags/{flag_key}")
def update_flag(
    flag_key: str,
    payload: FeatureFlagUpdateRequest,
    user: ReleaseActor,
    db: DbSession,
) -> dict[str, Any]:
    return _update_flag_impl(flag_key, payload, user, db)


@router.post("/feature-flags/{flag_key}")
def post_update_flag(
    flag_key: str,
    payload: FeatureFlagUpdateRequest,
    user: ReleaseActor,
    db: DbSession,
) -> dict[str, Any]:
    return _update_flag_impl(flag_key, payload, user, db)


@router.post("/feature-flags/{flag_key}/evaluate")
def evaluate_flag(
    flag_key: str,
    payload: FeatureFlagEvaluateRequest,
    _user: AuthUser,
    db: DbSession,
) -> dict[str, Any]:
    flag = db.get(FeatureFlag, flag_key)
    if not flag:
        raise DomainNotFoundError(f"Feature Flag 不存在：{flag_key}")
    decision = evaluate_feature_flag(
        db,
        flag_key,
        user_id=payload.user_id,
        case_id=payload.case_id,
        customer_id=payload.customer_id,
    )
    return {"ok": True, "decision": decision, "item": decision, **decision}


@router.get("/alerts")
def get_alerts(
    _user: AuthUser,
    db: DbSession,
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    return alerts_payload(db, status=status)


@router.get("/runbook")
def get_runbook(_user: AuthUser) -> dict[str, Any]:
    return runbook_payload()


@router.post("/alerts/{alert_id}/ack")
def post_alert_ack(alert_id: str, user: OperationsActor, db: DbSession) -> dict[str, Any]:
    with lock_for(f"alert:{alert_id}"):
        acknowledge_alert(
            db,
            alert_id=alert_id,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
    items = alerts_payload(db)["items"]
    detail = next((item for item in items if item["id"] == alert_id), None)
    return {"ok": True, "alert": detail, "item": detail}


@router.get("/traces")
def get_traces(
    _user: AuthUser,
    db: DbSession,
    case_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    query = select(ToolTrace).order_by(ToolTrace.created_at.desc()).limit(2000)
    if case_id:
        query = query.where(ToolTrace.case_id == case_id)
    spans = list(db.scalars(query))
    grouped: dict[str, list[ToolTrace]] = {}
    for span in spans:
        grouped.setdefault(span.trace_id, []).append(span)
    items: list[dict[str, Any]] = []
    for trace_id, trace_spans in list(grouped.items())[:limit]:
        failures = [span for span in trace_spans if span.status in {"failed", "error"}]
        items.append(
            {
                "trace_id": trace_id,
                "case_id": trace_spans[0].case_id,
                "status": "failed" if failures else "ok",
                "span_count": len(trace_spans),
                "failure_count": len(failures),
                "duration_ms": sum(span.duration_ms for span in trace_spans),
                "tokens": sum(span.tokens for span in trace_spans),
                "estimated_cost": round(sum(span.cost_estimate for span in trace_spans), 6),
                "first_seen_at": utc_iso(min(span.created_at for span in trace_spans)),
                "last_seen_at": utc_iso(max(span.created_at for span in trace_spans)),
                "spans": [trace_dict(span) for span in trace_spans],
            }
        )
    return {
        "items": items,
        "traces": items,
        "total": len(items),
        "note": "Structured summaries only; private chain-of-thought is never stored.",
    }


@router.get("/traces/{trace_id}")
def get_trace(trace_id: str, _user: AuthUser, db: DbSession) -> dict[str, Any]:
    return trace_detail(db, trace_id)


@router.get("/audit")
def get_audit(
    _user: AuthUser,
    db: DbSession,
    case_id: str | None = Query(default=None),
    action: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    return audit_payload(db, case_id=case_id, action=action, limit=limit)


@router.get("/audit/export")
def export_audit(
    _user: AuthUser,
    db: DbSession,
    format: Literal["json", "markdown", "md"] = Query(default="json"),
    case_id: str | None = Query(default=None),
    action: str | None = Query(default=None),
    limit: int = Query(default=1000, ge=1, le=5000),
) -> Response:
    payload = audit_payload(db, case_id=case_id, action=action, limit=limit)
    exported_at = utc_iso()
    stamp = exported_at.replace(":", "").replace("-", "").replace(".", "")
    if format == "json":
        content = {
            "exported_at": exported_at,
            "format": "json",
            "filters": {"case_id": case_id, "action": action},
            "count": payload["count"],
            "immutable": True,
            "items": payload["items"],
        }
        return JSONResponse(
            content=content,
            headers={
                "Content-Disposition": f'attachment; filename="payresolve-audit-{stamp}.json"',
                "Cache-Control": "no-store",
            },
        )
    lines = [
        "# PayResolve Agent 审计导出",
        "",
        f"- 导出时间（UTC）：{exported_at}",
        f"- 条数：{payload['count']}",
        f"- 筛选：case_id={case_id or '*'}；action={action or '*'}",
        "- 说明：审计记录只追加，本导出不修改原始记录。",
        "",
    ]
    for event in payload["items"]:
        lines.extend(
            [
                f"## {event['created_at']} · {event['action']}",
                f"- 操作者：{event['actor_id']} ({event['actor_role']})",
                f"- 对象：{event['object_type']} / {event['object_id']}",
                f"- Trace：{event['trace_id']}",
                f"- Case：{event['case_id'] or '-'}",
                f"- 载荷：`{json.dumps(event['payload'], ensure_ascii=False, sort_keys=True)}`",
                "",
            ]
        )
    return Response(
        content="\n".join(lines),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="payresolve-audit-{stamp}.md"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/jobs")
def get_jobs(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    return jobs_payload(db)


@router.post("/jobs/process-webhooks")
def post_process_webhooks(user: ReleaseActor, db: DbSession) -> dict[str, Any]:
    with lock_for("webhook:worker"):
        results = process_pending_webhooks(db)
        db.commit()
        return {"ok": True, "processed_count": len(results), "results": results}


@router.get("/outbox")
def get_outbox(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    return outbox_payload(db)


@router.get("/webhook-events")
def get_webhook_events_alias(
    _user: AuthUser,
    db: DbSession,
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    return webhook_events_payload(db, limit=limit)


@router.post("/admin/reset")
def post_admin_reset(
    user: OperationsActor,
    db: DbSession,
    payload: AdminResetRequest | None = None,
) -> dict[str, Any]:
    if payload and not payload.confirm:
        raise DomainValidationError("重置演示数据需要 confirm=true")
    with lock_for("admin:reset"):
        db.rollback()
        reset_schema()
        agent_store_reset = reset_agent_store_safely()
        with SessionLocal() as seed_db:
            seed_result = seed_demo(seed_db, run_initial_reconciliation=True)
            record_audit(
                seed_db,
                trace_id=new_id("trc", 14),
                action="admin.demo_reset",
                object_type="demo_database",
                object_id="local_synthetic_dataset",
                actor_type="human",
                actor_id=user.id,
                actor_role=user.role,
                payload={
                    "schema_reset": True,
                    "agent_store_reset": agent_store_reset,
                    "users": seed_result["users"],
                    "scenarios": seed_result["scenarios"],
                },
            )
            seed_db.commit()
        return {
            "ok": True,
            "reset": True,
            "schema_reset": True,
            "agent_store_reset": agent_store_reset,
            "users": seed_result["users"],
            "scenarios": seed_result["scenarios"],
            "data": "SYNTHETIC",
            "local_only": True,
        }
