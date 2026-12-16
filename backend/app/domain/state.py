from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Approval, Case
from ..services.audit import record_audit, utc_iso
from .errors import DomainNotFoundError, InvalidTransitionError


ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "NEW": {"COLLECTING"},
    "COLLECTING": {
        "WAITING_CUSTOMER",
        "WAITING_APPROVAL",
        "MANUAL_REVIEW",
        "READY_TO_EXECUTE",
    },
    "WAITING_CUSTOMER": {"COLLECTING", "MANUAL_REVIEW"},
    "WAITING_APPROVAL": {"READY_TO_EXECUTE", "MANUAL_REVIEW", "CLOSED"},
    "MANUAL_REVIEW": {"COLLECTING", "WAITING_APPROVAL", "RECONCILING", "CLOSED"},
    "READY_TO_EXECUTE": {"EXECUTING", "WAITING_APPROVAL", "MANUAL_REVIEW"},
    "EXECUTING": {"QUERYING_OUTCOME", "RECONCILING", "MANUAL_REVIEW"},
    "QUERYING_OUTCOME": {"RECONCILING", "MANUAL_REVIEW"},
    "RECONCILING": {"RESOLVED", "MANUAL_REVIEW"},
    "RESOLVED": {"CLOSED"},
    "CLOSED": set(),
}

STATE_LABELS = {
    "NEW": "新案例",
    "COLLECTING": "收集证据",
    "WAITING_CUSTOMER": "等待客户",
    "WAITING_APPROVAL": "等待审批",
    "MANUAL_REVIEW": "人工复核",
    "READY_TO_EXECUTE": "等待执行",
    "EXECUTING": "执行中",
    "QUERYING_OUTCOME": "查询结果",
    "RECONCILING": "对账确认",
    "RESOLVED": "已解决",
    "CLOSED": "已关闭",
}

MATERIAL_PLAN_FIELDS = (
    "intent",
    "action",
    "payment_id",
    "order_id",
    "customer_id",
    "refund_amount_minor",
    "amount_minor",
    "currency",
    "destination",
    "risk_level",
    "risk_flags",
    "required_approvals",
    "evidence_version",
    "policy_version",
    "fee_minor",
    "fee_bearer",
    "quote_version",
)


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def material_plan_payload(decision: dict[str, Any]) -> dict[str, Any]:
    return {key: decision.get(key) for key in MATERIAL_PLAN_FIELDS if key in decision}


def compute_plan_hash(decision: dict[str, Any]) -> str:
    return hashlib.sha256(
        canonical_json(material_plan_payload(decision)).encode("utf-8")
    ).hexdigest()


def append_timeline(
    case: Case,
    *,
    title: str,
    reason: str,
    actor: str,
    actor_role: str,
    event_type: str = "event",
    from_status: str | None = None,
    to_status: str | None = None,
    metadata: dict[str, Any] | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    context = copy.deepcopy(case.context_json or {})
    timeline = list(context.get("timeline", []))
    event = {
        "id": f"evt_{len(timeline) + 1:04d}",
        "type": event_type,
        "event": event_type,
        "title": title,
        "action": event_type,
        "reason": reason,
        "summary": reason,
        "actor": actor,
        "actor_role": actor_role,
        "from_status": from_status,
        "to_status": to_status,
        "status": to_status or event_type,
        "created_at": created_at or utc_iso(),
        "metadata": metadata or {},
    }
    timeline.append(event)
    context["timeline"] = timeline
    case.context_json = context
    return event


def transition_case(
    db: Session,
    case: Case,
    *,
    to_status: str,
    actor_id: str,
    actor_role: str,
    reason: str,
    trace_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> Case:
    original = case.status
    if original == to_status:
        return case
    allowed = ALLOWED_TRANSITIONS.get(original, set())
    if to_status not in allowed:
        raise InvalidTransitionError(
            f"案例不能从 {original} 直接迁移到 {to_status}",
            details={"from_status": original, "to_status": to_status},
        )
    case.status = to_status
    trace = trace_id or case.trace_id
    append_timeline(
        case,
        title=f"{STATE_LABELS.get(original, original)} → {STATE_LABELS.get(to_status, to_status)}",
        reason=reason,
        actor=actor_id,
        actor_role=actor_role,
        event_type="state_transition",
        from_status=original,
        to_status=to_status,
        metadata=metadata,
    )
    record_audit(
        db,
        trace_id=trace,
        case_id=case.id,
        action="case.state_transition",
        object_type="case",
        object_id=case.id,
        actor_type="human" if actor_role not in {"agent", "system"} else actor_role,
        actor_id=actor_id,
        actor_role=actor_role,
        payload={
            "from_status": original,
            "to_status": to_status,
            "reason": reason,
            "metadata": metadata or {},
        },
    )
    return case


def invalidate_approval(
    db: Session,
    case: Case,
    *,
    actor_id: str,
    actor_role: str,
    reason: str,
    new_status: str = "expired",
) -> Approval | None:
    approval = None
    if case.approval_id:
        approval = db.get(Approval, case.approval_id)
    if not approval:
        approval = db.scalar(
            select(Approval)
            .where(Approval.case_id == case.id)
            .order_by(Approval.created_at.desc())
        )
    if not approval or approval.status in {"expired", "invalidated", "cancelled"}:
        return approval
    approval.status = new_status
    approval.decision_reason = reason
    append_timeline(
        case,
        title="审批已失效",
        reason=reason,
        actor=actor_id,
        actor_role=actor_role,
        event_type="approval_invalidated",
        metadata={"approval_id": approval.id, "previous_status": approval.status},
    )
    record_audit(
        db,
        trace_id=case.trace_id,
        case_id=case.id,
        action="approval.invalidated",
        object_type="approval",
        object_id=approval.id,
        actor_type="human" if actor_role not in {"agent", "system"} else actor_role,
        actor_id=actor_id,
        actor_role=actor_role,
        payload={"reason": reason, "plan_hash": approval.plan_hash},
    )
    return approval


def require_case(db: Session, case_id: str) -> Case:
    case = db.get(Case, case_id)
    if not case:
        raise DomainNotFoundError(f"案例不存在：{case_id}")
    return case
