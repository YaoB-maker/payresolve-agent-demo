from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agent.policies import PolicyRepository
from ..models import (
    Case,
    CaseMessage,
    Customer,
    Dispute,
    Invoice,
    Job,
    Order,
    Payment,
    Policy,
    ProviderOperation,
    Subscription,
    utcnow,
)
from ..services.audit import (
    enqueue_job,
    new_id,
    persist_outbox,
    record_audit,
    record_trace,
    utc_iso,
)
from .errors import (
    DomainConflictError,
    DomainForbiddenError,
    DomainNotFoundError,
    DomainValidationError,
    InvalidTransitionError,
)
from .ledger import post_dispute_hold, post_dispute_outcome


ALLOWED_DISPUTE_OUTCOMES = {"won", "lost"}
REVIEW_METADATA_KEYS = (
    "review",
    "reviewed",
    "reviewed_by",
    "reviewed_role",
    "reviewed_at",
    "review_note",
    "reviewed_draft_version",
    "reviewed_draft_hash",
    "reviewed_policy_doc_id",
    "reviewed_policy_version",
    "reviewed_case_id",
    "reviewed_evidence_hash",
)


def dispute_dict(db: Session, dispute: Dispute) -> dict[str, Any]:
    payment = db.get(Payment, dispute.payment_id)
    order = db.get(Order, payment.order_id) if payment else None
    customer = db.get(Customer, order.customer_id) if order else None
    metadata = dispute.metadata_json or {}
    now = utcnow()
    remaining_seconds = int((dispute.evidence_deadline - now).total_seconds())
    return {
        "id": dispute.id,
        "payment_id": dispute.payment_id,
        "order_id": order.id if order else None,
        "customer_id": order.customer_id if order else None,
        "customer": (
            {
                "id": customer.id,
                "name": customer.name,
                "email": customer.email,
                "region": customer.region,
            }
            if customer
            else None
        ),
        "provider": dispute.provider,
        "provider_dispute_id": dispute.provider_dispute_id,
        "status": dispute.status,
        "amount_minor": dispute.amount_minor,
        "currency": dispute.currency,
        "reason_code": dispute.reason_code,
        "evidence_deadline": utc_iso(dispute.evidence_deadline),
        "days_remaining": max(0, remaining_seconds // 86400),
        "evidence_draft": dispute.evidence_draft,
        "draft_preview": (
            dispute.evidence_draft[:320] + ("…" if len(dispute.evidence_draft or "") > 320 else "")
            if dispute.evidence_draft
            else None
        ),
        "evidence_notes": dispute.evidence_notes,
        "outcome": dispute.outcome,
        "lifecycle": metadata.get("lifecycle", []),
        "provisional_hold_posted": bool(metadata.get("provisional_hold_posted", False)),
        "simulated": True,
        "real_submission": False,
        "submitted_to_card_network": False,
        "metadata": metadata,
        "created_at": utc_iso(dispute.created_at),
        "updated_at": utc_iso(dispute.updated_at),
    }


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _current_dispute_policy(db: Session, *, as_of: datetime | None = None) -> dict[str, Any]:
    moment = _naive_utc(as_of or utcnow())
    rows = list(
        db.scalars(
            select(Policy)
            .where(Policy.doc_id == "POL-DIS-008")
            .order_by(Policy.effective_from.desc(), Policy.created_at.desc())
        )
    )
    applicable = []
    for row in rows:
        if (row.status or "").strip().lower() not in {"published", "active"}:
            continue
        effective_from = _naive_utc(row.effective_from)
        effective_to = _naive_utc(row.effective_to) if row.effective_to else None
        if effective_from <= moment and (effective_to is None or effective_to >= moment):
            applicable.append(row)
    if applicable:
        row = applicable[0]
        sections = row.sections_json or []
        section = next(
            (
                item
                for item in sections
                if isinstance(item, dict) and str(item.get("section_id")) == "9.1"
            ),
            next((item for item in sections if isinstance(item, dict)), {}),
        )
        return {
            "doc_id": row.doc_id,
            "title": row.title,
            "category": row.category,
            "version": row.version,
            "section_id": str(section.get("section_id") or "9.1"),
            "section_title": str(section.get("title") or "Chargeback lifecycle"),
            "text": str(section.get("text") or row.content or ""),
            "effective_from": utc_iso(row.effective_from),
            "effective_to": utc_iso(row.effective_to) if row.effective_to else None,
            "source": "policy_table",
        }

    repository = PolicyRepository()
    document = repository.get("POL-DIS-008")
    if document is not None and document.status == "published":
        current_date = moment.date()
        if document.effective_from <= current_date and (
            document.effective_to is None or document.effective_to >= current_date
        ):
            section = next(
                (item for item in document.sections if item.section_id == "9.1"),
                document.sections[0] if document.sections else None,
            )
            if section is not None:
                return {
                    "doc_id": document.doc_id,
                    "title": document.title,
                    "category": document.category,
                    "version": document.version,
                    "section_id": section.section_id,
                    "section_title": section.title,
                    "text": section.text,
                    "effective_from": document.effective_from.isoformat(),
                    "effective_to": (
                        document.effective_to.isoformat() if document.effective_to else None
                    ),
                    "source": "policy_repository",
                    "kb_version": repository.version,
                }
    raise DomainConflictError(
        "当前没有生效的拒付政策版本，不能生成申诉草稿",
        code="dispute_policy_unavailable",
        details={"doc_id": "POL-DIS-008", "as_of": utc_iso(moment)},
    )


def _linked_case_for_dispute(
    db: Session,
    dispute: Dispute,
    payment: Payment,
    order: Order | None,
) -> Case | None:
    metadata = dispute.metadata_json or {}
    explicit_id = metadata.get("case_id")
    if explicit_id:
        explicit = db.get(Case, str(explicit_id))
        if explicit and (not order or explicit.customer_id == order.customer_id):
            return explicit
    linked: list[Case] = []
    for case in db.scalars(select(Case).order_by(Case.created_at.desc())):
        context = case.context_json or {}
        dataset = context.get("dataset") or {}
        decision = case.decision_json or {}
        if dataset.get("dispute_id") == dispute.id or decision.get("related_dispute_id") == dispute.id:
            linked.append(case)
            continue
        if order and case.customer_id == order.customer_id and (
            dataset.get("order_id") == order.id
            or payment.id in (dataset.get("payment_ids") or [])
        ):
            linked.append(case)
    return linked[0] if linked else None


def _build_draft_evidence(
    db: Session,
    dispute: Dispute,
    payment: Payment,
    order: Order | None,
    customer: Customer | None,
    tone: str,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    case = _linked_case_for_dispute(db, dispute, payment, order)
    policy = _current_dispute_policy(db)
    messages: list[CaseMessage] = []
    case_evidence: list[dict[str, Any]] = []
    if case:
        all_messages = list(
            db.scalars(
                select(CaseMessage)
                .where(CaseMessage.case_id == case.id)
                .order_by(CaseMessage.created_at.asc())
            )
        )
        messages = [message for message in all_messages if message.role == "customer"][-5:]
        for item in (case.evidence_json or [])[:10]:
            if not isinstance(item, dict):
                continue
            case_evidence.append(
                {
                    "id": item.get("id"),
                    "type": item.get("type"),
                    "title": item.get("title") or item.get("type") or "Evidence item",
                    "summary": item.get("summary") or item.get("content") or "",
                    "source": item.get("source"),
                    "ref_id": item.get("ref_id"),
                }
            )
    communications = [
            f"- {utc_iso(message.created_at)}: {message.content[:240]}"
            for message in messages
    ]
    if case and not communications:
        communications = ["- The linked case has no customer correspondence yet."]
    if not case:
        communications = [
            "- No linked case is associated with this dispute; no cross-case correspondence was used."
        ]
    case_evidence_lines = [
        f"- {item['title']}: {str(item['summary'])[:260]}"
        for item in case_evidence
    ] or [
        "- No structured case evidence is linked to this dispute."
        if not case
        else "- The linked case has no structured evidence entries."
    ]
    order_meta = (order.metadata_json or {}) if order else {}
    tracking = order_meta.get("tracking_number")
    delivered = bool(order_meta.get("delivery_confirmed", False))
    fulfillment_lines = [
        f"- Order: {order.id if order else 'not available'}",
        f"- Description: {order.description if order else 'not available'}",
        f"- Fulfillment status: {order.fulfillment_status if order else 'not available'}",
        f"- Fulfillment count: {order.fulfillment_count if order else 0}",
        f"- Delivery confirmation: {'confirmed' if delivered else 'not confirmed'}",
        f"- Tracking reference: {tracking or 'not available'}",
    ]
    tone_line = {
        "concise": "Tone: concise and factual.",
        "formal": "Tone: formal evidence response.",
        "empathetic": "Tone: factual with customer-friendly context.",
    }.get(tone, "Tone: concise and factual.")
    amount = f"{dispute.currency} {dispute.amount_minor / 100:.2f}"
    payment_events: list[dict[str, Any]] = [
        {
            "at": utc_iso(payment.created_at),
            "event": "payment.recorded",
            "status": payment.status,
            "source": "payments",
            "amount_minor": payment.amount_minor,
            "currency": payment.currency,
        }
    ]
    if payment.captured_at:
        payment_events.append(
            {
                "at": utc_iso(payment.captured_at),
                "event": "payment.captured",
                "status": "captured",
                "source": "payments",
            }
        )
    operations = list(
        db.scalars(
            select(ProviderOperation)
            .where(ProviderOperation.external_id == payment.provider_payment_id)
            .order_by(ProviderOperation.created_at.asc())
        )
    )
    for operation in operations:
        payment_events.append(
            {
                "at": utc_iso(operation.created_at),
                "event": f"provider.{operation.operation_type}",
                "status": operation.status,
                "source": "provider_operations",
                "operation_id": operation.id,
            }
        )
    for event in (dispute.metadata_json or {}).get("lifecycle", []):
        if isinstance(event, dict):
            payment_events.append(
                {
                    "at": event.get("at"),
                    "event": f"dispute.{event.get('status', 'event')}",
                    "status": event.get("status"),
                    "source": "dispute_lifecycle",
                }
            )
    payment_event_lines = [
        f"- {item.get('at') or 'unknown'}: {item['event']} ({item.get('status') or 'n/a'}, {item['source']})"
        for item in payment_events
    ]
    snapshot: dict[str, Any] = {
        "case_id": case.id if case else None,
        "payment_id": payment.id,
        "order_id": order.id if order else None,
        "amount_minor": dispute.amount_minor,
        "currency": dispute.currency,
        "linked_case": (
            {
                "id": case.id,
                "title": case.title,
                "scenario_key": case.scenario_key,
                "status": case.status,
                "scenario_version": (case.context_json or {}).get("dataset_version"),
            }
            if case
            else None
        ),
        "payment": {
            "id": payment.id,
            "provider": payment.provider,
            "provider_payment_id": payment.provider_payment_id,
            "status": payment.status,
            "amount_minor": payment.amount_minor,
            "currency": payment.currency,
            "captured_at": utc_iso(payment.captured_at) if payment.captured_at else None,
            "card_last4": (payment.metadata_json or {}).get("card_last4"),
            "acquiring_id": (payment.metadata_json or {}).get("acquiring_id"),
        },
        "order": {
            "id": order.id if order else None,
            "description": order.description if order else None,
            "status": order.status if order else None,
            "fulfillment_status": order.fulfillment_status if order else None,
            "fulfillment_count": order.fulfillment_count if order else 0,
            "tracking_number": tracking,
            "delivery_confirmed": delivered,
        },
        "case_evidence": case_evidence,
        "communications": [
            {
                "id": message.id,
                "role": message.role,
                "created_at": utc_iso(message.created_at),
                "content": message.content[:1000],
            }
            for message in messages
        ],
        "payment_events": payment_events,
        "policy": policy,
    }
    snapshot_hash = hashlib.sha256(
        json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    draft = "\n".join(
        [
            "CHARGEBACK EVIDENCE DRAFT (SIMULATED — HUMAN REVIEW REQUIRED)",
            "",
            f"Provider: {dispute.provider}",
            f"Provider dispute ID: {dispute.provider_dispute_id}",
            f"Payment: {payment.provider_payment_id}",
            f"Disputed amount: {amount}",
            f"Reason code: {dispute.reason_code}",
            f"Evidence deadline: {utc_iso(dispute.evidence_deadline)}",
            tone_line,
            "",
            "1. TRANSACTION SUMMARY",
            (
                f"Customer {customer.name if customer else 'unknown'} made a synthetic card payment "
                f"of {payment.currency} {payment.amount_minor / 100:.2f} for {order.description if order else 'the order'}."
            ),
            f"Payment status: {payment.status}; captured_at: {utc_iso(payment.captured_at) if payment.captured_at else 'not captured'}.",
            "",
            "2. LINKED CASE EVIDENCE",
            (
                f"- Linked case: {case.id} ({case.title}), status={case.status}, dataset_version={(case.context_json or {}).get('dataset_version')}"
                if case
                else "- Linked case: none. No unrelated case evidence was substituted."
            ),
            "- Structured case evidence:",
            *case_evidence_lines,
            "- Payment and dispute event timeline:",
            *payment_event_lines,
            "",
            "3. FULFILLMENT AND DELIVERY EVIDENCE",
            *fulfillment_lines,
            "",
            "4. LINKED CASE CUSTOMER COMMUNICATIONS",
            *communications,
            "",
            "5. POLICY BASIS",
            f"- {policy['doc_id']} {policy['version']} §{policy['section_id']} ({policy['section_title']}): {policy['text']}",
            f"- Policy snapshot source: {policy['source']}; effective_from={policy['effective_from']}; snapshot_hash={snapshot_hash}.",
            "- The demo never submits directly to a real card network; a human must review and confirm the snapshot before simulated submission.",
            "",
            "6. REQUESTED DECISION",
            "Please review the documented fulfillment evidence above and evaluate whether the disputed amount should be reversed.",
            "",
            "LIMITATION: Missing facts are marked as unavailable and were not inferred or fabricated.",
        ]
    )
    return draft, snapshot, policy


def draft_dispute_evidence(
    db: Session,
    *,
    dispute_id: str,
    tone: str = "formal",
    actor_id: str = "system",
    actor_role: str = "system",
) -> Dispute:
    dispute = db.get(Dispute, dispute_id)
    if not dispute:
        raise DomainNotFoundError(f"拒付单不存在：{dispute_id}")
    if dispute.status in {"submitted", "won", "lost"}:
        raise DomainConflictError(
            f"拒付已处于 {dispute.status}，不能覆盖已提交材料",
            details={"status": dispute.status},
        )
    payment = db.get(Payment, dispute.payment_id)
    if not payment:
        raise DomainNotFoundError("拒付关联支付不存在")
    order = db.get(Order, payment.order_id)
    customer = db.get(Customer, order.customer_id) if order else None
    normalized_tone = (tone or "formal").strip().lower()
    if normalized_tone not in {"formal", "concise", "empathetic"}:
        normalized_tone = "formal"
    draft, evidence_snapshot, policy = _build_draft_evidence(
        db, dispute, payment, order, customer, normalized_tone
    )
    metadata = dict(dispute.metadata_json or {})
    history = list(metadata.get("draft_history", []))
    version = len(history) + 1
    draft_hash = hashlib.sha256(draft.encode("utf-8")).hexdigest()
    evidence_hash = hashlib.sha256(
        json.dumps(evidence_snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    generated_at = utc_iso()
    for key in REVIEW_METADATA_KEYS:
        metadata.pop(key, None)
    history.append(
        {
            "version": version,
            "tone": normalized_tone,
            "created_at": generated_at,
            "actor": actor_id,
            "draft_hash": draft_hash,
            "evidence_hash": evidence_hash,
            "policy": policy,
            "evidence_snapshot": evidence_snapshot,
        }
    )
    metadata["draft_history"] = history
    metadata["draft_version"] = version
    metadata["draft_tone"] = normalized_tone
    metadata["draft_requires_human_review"] = True
    metadata["draft_hash"] = draft_hash
    metadata["draft_generated_at"] = generated_at
    metadata["evidence_snapshot"] = evidence_snapshot
    metadata["evidence_hash"] = evidence_hash
    metadata["case_id"] = evidence_snapshot.get("case_id")
    metadata["policy_doc_id"] = policy["doc_id"]
    metadata["policy_version"] = policy["version"]
    metadata["policy_section"] = policy["section_id"]
    metadata["policy_snapshot"] = policy
    metadata["simulated"] = True
    lifecycle = list(metadata.get("lifecycle", []))
    lifecycle.append({"status": "draft_ready", "at": utc_iso(), "version": version})
    metadata["lifecycle"] = lifecycle
    dispute.metadata_json = metadata
    dispute.evidence_draft = draft
    dispute.status = "draft_ready"
    record_audit(
        db,
        trace_id=f"trc_{dispute.id}",
        action="dispute.evidence_drafted",
        object_type="dispute",
        object_id=dispute.id,
        actor_type="human" if actor_role not in {"system", "agent"} else actor_role,
        actor_id=actor_id,
        actor_role=actor_role,
        payload={
            "tone": normalized_tone,
            "draft_version": version,
            "case_id": metadata.get("case_id"),
            "policy_doc_id": policy["doc_id"],
            "policy_version": policy["version"],
            "policy_section": policy["section_id"],
            "draft_hash": draft_hash,
            "evidence_hash": evidence_hash,
            "evidence_fields": [
                "linked_case",
                "payment_events",
                "order",
                "fulfillment",
                "communications",
                "policy",
            ],
            "real_submission": False,
        },
    )
    record_trace(
        db,
        trace_id=f"trc_{dispute.id}",
        agent_name="dispute-evidence-agent",
        tool_name="dispute.build_evidence_draft",
        input_summary={"dispute_id": dispute.id, "tone": normalized_tone},
        output_summary={
            "version": version,
            "characters": len(draft),
            "case_id": metadata.get("case_id"),
            "policy_version": policy["version"],
        },
        duration_ms=36,
        tokens=420,
        cost_estimate=0.0008,
    )
    return dispute


def submit_dispute(
    db: Session,
    *,
    dispute_id: str,
    note: str = "",
    reviewed: bool | None = None,
    actor_id: str,
    actor_role: str,
) -> Dispute:
    dispute = db.get(Dispute, dispute_id)
    if not dispute:
        raise DomainNotFoundError(f"拒付单不存在：{dispute_id}")
    if dispute.status in {"submitted", "won", "lost"}:
        return dispute
    if actor_role not in {"operator", "risk"}:
        raise DomainForbiddenError("只有运营或风控/财务角色可以人工审核并提交拒付材料")
    if dispute.status != "draft_ready":
        raise InvalidTransitionError(
            f"拒付状态 {dispute.status} 不能提交；必须先生成并审核草稿",
            details={"from_status": dispute.status, "to_status": "submitted", "required_status": "draft_ready"},
        )
    if not dispute.evidence_draft:
        raise DomainValidationError("必须先由人工审核并生成英文申诉草稿，才能模拟提交")
    metadata = dict(dispute.metadata_json or {})
    draft_hash = str(metadata.get("draft_hash") or "")
    actual_hash = hashlib.sha256(dispute.evidence_draft.encode("utf-8")).hexdigest()
    if not draft_hash or draft_hash != actual_hash or not metadata.get("evidence_hash"):
        raise DomainConflictError(
            "拒付草稿完整性校验失败，请重新生成草稿后再审核",
            code="dispute_draft_integrity_failed",
        )
    if not metadata.get("policy_version") or not metadata.get("policy_doc_id"):
        raise DomainConflictError(
            "拒付草稿缺少政策快照，请重新生成草稿",
            code="dispute_policy_snapshot_missing",
        )
    normalized_note = (note or "").strip()
    if reviewed is False:
        raise DomainConflictError(
            "拒付模拟提交需要人工完成审核确认",
            code="dispute_review_required",
            details={"reviewed": False},
        )
    if reviewed is not True and not normalized_note:
        raise DomainConflictError(
            "拒付模拟提交需要人工审核记录：请传入 reviewed=true 或填写审核备注",
            code="dispute_review_required",
            details={"requires": ["reviewed", "note"]},
        )
    now_iso = utc_iso()
    review_record = {
        "reviewed_by": actor_id,
        "reviewed_role": actor_role,
        "reviewed_at": now_iso,
        "review_note": normalized_note or "人工确认已审核申诉草稿与证据快照",
        "draft_version": metadata.get("draft_version"),
        "draft_hash": draft_hash,
        "evidence_hash": metadata.get("evidence_hash"),
        "policy_doc_id": metadata.get("policy_doc_id"),
        "policy_version": metadata.get("policy_version"),
        "policy_section": metadata.get("policy_section"),
        "case_id": metadata.get("case_id"),
    }
    lifecycle = list(metadata.get("lifecycle", []))
    lifecycle.append(
        {
            "status": "reviewed",
            "at": now_iso,
            "by": actor_id,
            "role": actor_role,
            "draft_version": metadata.get("draft_version"),
            "draft_hash": draft_hash,
        }
    )
    lifecycle.append({"status": "submitted", "at": now_iso, "simulated": True})
    metadata.update(
        {
            "lifecycle": lifecycle,
            "review": review_record,
            "reviewed": True,
            "reviewed_by": actor_id,
            "reviewed_role": actor_role,
            "reviewed_at": now_iso,
            "review_note": review_record["review_note"],
            "reviewed_draft_version": metadata.get("draft_version"),
            "reviewed_draft_hash": draft_hash,
            "reviewed_policy_doc_id": metadata.get("policy_doc_id"),
            "reviewed_policy_version": metadata.get("policy_version"),
            "reviewed_case_id": metadata.get("case_id"),
            "reviewed_evidence_hash": metadata.get("evidence_hash"),
            "submitted_at": now_iso,
            "submitted_by": actor_id,
            "submitted_role": actor_role,
            "submitted_note": normalized_note,
            "simulation_only": True,
            "submitted_to_real_network": False,
        }
    )
    dispute.metadata_json = metadata
    dispute.status = "submitted"
    enqueue_job(
        db,
        kind="dispute.simulated_submission",
        payload={
            "dispute_id": dispute.id,
            "provider": dispute.provider,
            "simulation_only": True,
        },
        idempotency_key=f"dispute_submit:{dispute.id}",
    )
    job = db.scalar(
        select(Job).where(Job.idempotency_key == f"dispute_submit:{dispute.id}")
    )
    if job:
        job.status = "completed"
        job.attempts = 1
    persist_outbox(
        db,
        aggregate_type="dispute",
        aggregate_id=dispute.id,
        event_type="dispute.simulated_submitted",
        payload={
            "dispute_id": dispute.id,
            "provider_dispute_id": dispute.provider_dispute_id,
            "simulation_only": True,
        },
        idempotency_key=f"outbox:dispute_submit:{dispute.id}",
    )
    record_audit(
        db,
        trace_id=f"trc_{dispute.id}",
        action="dispute.review_recorded",
        object_type="dispute",
        object_id=dispute.id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload=review_record,
    )
    record_audit(
        db,
        trace_id=f"trc_{dispute.id}",
        action="dispute.submitted_simulated",
        object_type="dispute",
        object_id=dispute.id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={
            "note": normalized_note,
            "reviewed_by": actor_id,
            "reviewed_at": now_iso,
            "draft_version": metadata.get("draft_version"),
            "draft_hash": draft_hash,
            "policy_doc_id": metadata.get("policy_doc_id"),
            "policy_version": metadata.get("policy_version"),
            "case_id": metadata.get("case_id"),
            "simulation_only": True,
            "real_submission": False,
            "provider": dispute.provider,
        },
    )
    return dispute


def apply_dispute_outcome(
    db: Session,
    *,
    dispute_id: str,
    outcome: str,
    note: str = "",
    actor_id: str,
    actor_role: str,
    simulated_event_id: str | None = None,
) -> tuple[Dispute, str | None]:
    dispute = db.get(Dispute, dispute_id)
    if not dispute:
        raise DomainNotFoundError(f"拒付单不存在：{dispute_id}")
    normalized = (outcome or "").strip().lower()
    if normalized not in ALLOWED_DISPUTE_OUTCOMES:
        raise DomainValidationError("拒付结果只能是 won 或 lost")
    if dispute.status in ALLOWED_DISPUTE_OUTCOMES:
        if dispute.outcome == normalized or dispute.status == normalized:
            return dispute, (dispute.metadata_json or {}).get("outcome_voucher_id")
        raise DomainConflictError("拒付已写入相反终态，不能覆盖")
    if dispute.status != "submitted":
        raise InvalidTransitionError(
            f"拒付状态 {dispute.status} 不能回写结果；必须已由人工审核并模拟提交",
            details={
                "from_status": dispute.status,
                "to_status": normalized,
                "required_status": "submitted",
            },
        )
    metadata = dict(dispute.metadata_json or {})
    payment = db.get(Payment, dispute.payment_id)
    if not payment:
        raise DomainNotFoundError("拒付关联支付不存在")
    if not metadata.get("provisional_hold_posted"):
        post_dispute_hold(db, dispute_id=dispute.id, payment=payment)
        metadata["provisional_hold_posted"] = True
    voucher_id, _, _ = post_dispute_outcome(
        db,
        dispute_id=dispute.id,
        outcome=normalized,
        amount_minor=dispute.amount_minor,
        currency=dispute.currency,
        memo=(
            f"Manual dispute outcome {normalized}; simulated={bool(simulated_event_id)}; note={note.strip()}"
        ),
    )
    now_iso = utc_iso()
    lifecycle = list(metadata.get("lifecycle", []))
    lifecycle.append(
        {
            "status": normalized,
            "at": now_iso,
            "simulated": True,
            "event_id": simulated_event_id,
        }
    )
    metadata.update(
        {
            "lifecycle": lifecycle,
            "outcome_voucher_id": voucher_id,
            "outcome_note": note.strip(),
            "outcome_recorded_by": actor_id,
            "outcome_recorded_role": actor_role,
            "outcome_simulated": True,
        }
    )
    dispute.metadata_json = metadata
    dispute.status = normalized
    dispute.outcome = normalized
    persist_outbox(
        db,
        aggregate_type="dispute",
        aggregate_id=dispute.id,
        event_type=f"dispute.{normalized}",
        payload={
            "dispute_id": dispute.id,
            "outcome": normalized,
            "voucher_id": voucher_id,
            "simulated": True,
        },
        idempotency_key=f"outbox:dispute_outcome:{dispute.id}:{normalized}",
    )
    record_audit(
        db,
        trace_id=f"trc_{dispute.id}",
        action=f"dispute.{normalized}",
        object_type="dispute",
        object_id=dispute.id,
        actor_type="human" if actor_role not in {"system"} else "system",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={
            "outcome": normalized,
            "voucher_id": voucher_id,
            "note": note.strip(),
            "real_card_network": False,
        },
    )
    return dispute, voucher_id


def open_dispute_from_webhook(
    db: Session,
    *,
    payment: Payment,
    provider_dispute_id: str,
    amount_minor: int,
    currency: str,
    reason_code: str,
    event_id: str,
) -> Dispute:
    existing = db.scalar(
        select(Dispute).where(
            Dispute.provider == payment.provider,
            Dispute.provider_dispute_id == provider_dispute_id,
        )
    )
    if existing:
        return existing
    if currency.upper() != payment.currency:
        raise DomainValidationError("拒付币种与原支付不一致")
    if amount_minor <= 0 or amount_minor > payment.amount_minor:
        raise DomainValidationError("拒付金额超过原支付金额")
    now = utcnow()
    order = db.get(Order, payment.order_id)
    linked_case_id = None
    for candidate in db.scalars(select(Case).order_by(Case.created_at.desc())):
        dataset = (candidate.context_json or {}).get("dataset") or {}
        if payment.id in (dataset.get("payment_ids") or []) or (
            order and dataset.get("order_id") == order.id and candidate.customer_id == payment.customer_id
        ):
            linked_case_id = candidate.id
            break
    dispute = Dispute(
        id=new_id("dp", 12),
        payment_id=payment.id,
        provider=payment.provider,
        provider_dispute_id=provider_dispute_id,
        status="evidence_required",
        amount_minor=amount_minor,
        currency=payment.currency,
        reason_code=reason_code,
        evidence_deadline=now + timedelta(days=7),
        metadata_json={
            "lifecycle": [
                {"status": "notice_received", "at": utc_iso(now), "event_id": event_id},
                {"status": "evidence_required", "at": utc_iso(now), "event_id": event_id},
            ],
            "provisional_hold_posted": False,
            "simulated": True,
            "webhook_event_id": event_id,
            "case_id": linked_case_id,
        },
    )
    db.add(dispute)
    db.flush()
    post_dispute_hold(db, dispute_id=dispute.id, payment=payment)
    metadata = dict(dispute.metadata_json or {})
    metadata["provisional_hold_posted"] = True
    dispute.metadata_json = metadata
    return dispute


def disputes_payload(db: Session, *, status: str | None = None) -> dict[str, Any]:
    query = select(Dispute).order_by(Dispute.created_at.desc())
    if status:
        query = query.where(Dispute.status == status)
    disputes = list(db.scalars(query))
    return {
        "items": [dispute_dict(db, dispute) for dispute in disputes],
        "counts": {
            state: sum(1 for item in disputes if item.status == state)
            for state in sorted({item.status for item in disputes})
        },
        "simulation_only": True,
        "real_submission": False,
    }
