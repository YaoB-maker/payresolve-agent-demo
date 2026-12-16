from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import (
    Alert,
    Case,
    Customer,
    Dispute,
    EmailOutbox,
    Invoice,
    Job,
    Order,
    Payment,
    ProviderOperation,
    Refund,
    Subscription,
    WebhookEvent,
    utcnow,
)
from ..providers import ProviderError, get_adapter, verify_hmac_signature
from ..services.audit import (
    enqueue_job,
    new_id,
    persist_outbox,
    record_audit,
    record_trace,
    sanitize_payload,
    simulate_email,
    utc_iso,
)
from .disputes import apply_dispute_outcome, open_dispute_from_webhook
from .errors import DomainConflictError, DomainError, DomainNotFoundError, DomainValidationError
from .ledger import post_capture_voucher
from .refunds import apply_refund_webhook_status
from .state import transition_case


REFUND_EVENTS = {
    "refund.processing",
    "refund.updated",
    "refund.succeeded",
    "refund.failed",
}
PAYMENT_EVENTS = {
    "payment.succeeded",
    "payment.failed",
    "payment.requires_action",
}
DISPUTE_EVENTS = {"dispute.opened", "dispute.won", "dispute.lost"}
KNOWN_EVENTS = REFUND_EVENTS | PAYMENT_EVENTS | DISPUTE_EVENTS


def _event_data(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    if isinstance(data, dict):
        return {**payload, **data}
    return payload


def _sequence(payload: dict[str, Any]) -> int:
    data = _event_data(payload)
    for key in ("sequence_no", "sequence", "seq"):
        value = data.get(key)
        if value is not None:
            try:
                return int(value)
            except (TypeError, ValueError):
                return 0
    return 0


def webhook_event_dict(event: WebhookEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "provider": event.provider,
        "event_id": event.event_id,
        "event_type": event.event_type,
        "signature_valid": event.signature_valid,
        "payload_hash": event.payload_hash,
        "payload": event.payload_json,
        "status": event.status,
        "sequence_no": event.sequence_no,
        "processed_at": utc_iso(event.processed_at) if event.processed_at else None,
        "error": event.error,
        "created_at": utc_iso(event.created_at),
    }


def ingest_webhook(
    db: Session,
    *,
    provider_id: str,
    payload_bytes: bytes,
    signature: str,
    timestamp: str,
    event_id_header: str | None = None,
) -> dict[str, Any]:
    normalized_provider = (provider_id or "").strip().lower().replace(".", "_").replace("-", "_")
    if normalized_provider in {"local", "simulator"}:
        normalized_provider = "local_simulator"
    settings = get_settings()
    payload_hash = hashlib.sha256(payload_bytes).hexdigest()
    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Webhook JSON body must be an object")
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
        event_id = event_id_header or f"invalid_{new_id('evt', 8)}"
        existing = db.scalar(
            select(WebhookEvent).where(
                WebhookEvent.provider == normalized_provider,
                WebhookEvent.event_id == event_id,
            )
        )
        if existing:
            return {
                "accepted": False,
                "duplicate": True,
                "status_code": 400,
                "error": "invalid_json",
                "event": webhook_event_dict(existing),
            }
        event = WebhookEvent(
            id=new_id("whe", 14),
            provider=normalized_provider,
            event_id=event_id,
            event_type="invalid_json",
            signature_valid=False,
            payload_hash=payload_hash,
            payload_json={"parse_error": str(exc)},
            status="rejected",
            sequence_no=0,
            processed_at=utcnow(),
            error="invalid_json",
        )
        db.add(event)
        db.flush()
        record_audit(
            db,
            trace_id=f"trc_{event.id}",
            action="webhook.rejected",
            object_type="webhook_event",
            object_id=event.id,
            actor_type="system",
            actor_id="webhook",
            actor_role="system",
            payload={"provider": normalized_provider, "reason": "invalid_json"},
        )
        return {
            "accepted": False,
            "duplicate": False,
            "status_code": 400,
            "error": "invalid_json",
            "event": webhook_event_dict(event),
        }

    payload_event_id = payload.get("event_id") or payload.get("id")
    event_id = str(payload_event_id or event_id_header or f"evt_{new_id('x', 8)}")
    event_type = str(payload.get("event_type") or payload.get("type") or "unknown")

    secret = ""
    if normalized_provider == "local_simulator":
        secret = settings.webhook_secret
    else:
        try:
            credentials = json.loads(settings.provider_credentials_json or "{}")
            secret = str((credentials.get(normalized_provider) or {}).get("webhook_secret", ""))
        except json.JSONDecodeError:
            secret = ""
    signature_valid = verify_hmac_signature(
        payload=payload_bytes,
        signature=signature,
        timestamp=timestamp,
        secret=secret,
        tolerance_seconds=settings.webhook_tolerance_seconds,
    )
    sanitized = sanitize_payload(payload)
    existing = db.scalar(
        select(WebhookEvent).where(
            WebhookEvent.provider == normalized_provider,
            WebhookEvent.event_id == event_id,
        )
    )
    if existing:
        if signature_valid and existing.signature_valid:
            return {
                "accepted": True,
                "duplicate": True,
                "status_code": 200,
                "event": webhook_event_dict(existing),
                "processing": {"duplicate": True, "applied": False},
            }
        if signature_valid and not existing.signature_valid:
            existing.event_type = event_type
            existing.signature_valid = True
            existing.payload_hash = payload_hash
            existing.payload_json = sanitized
            existing.status = "received"
            existing.sequence_no = _sequence(payload)
            existing.processed_at = None
            existing.error = None
            db.flush()
            record_audit(
                db,
                trace_id=f"trc_{existing.id}",
                action="webhook.received_after_rejected",
                object_type="webhook_event",
                object_id=existing.id,
                actor_type="system",
                actor_id="webhook",
                actor_role="system",
                payload={
                    "provider": normalized_provider,
                    "event_id": event_id,
                    "event_type": event_type,
                    "payload_hash": payload_hash,
                    "signature_valid": True,
                },
            )
            return {
                "accepted": True,
                "duplicate": False,
                "status_code": 202,
                "event": webhook_event_dict(existing),
            }
        record_audit(
            db,
            trace_id=f"trc_{existing.id}",
            action="webhook.rejected",
            object_type="webhook_event",
            object_id=existing.id,
            actor_type="system",
            actor_id="webhook",
            actor_role="system",
            payload={
                "provider": normalized_provider,
                "event_id": event_id,
                "reason": "invalid_signature_or_timestamp",
                "business_state_changed": False,
                "duplicate_event_id": True,
            },
        )
        return {
            "accepted": False,
            "duplicate": False,
            "status_code": 401,
            "error": "invalid_signature_or_timestamp",
            "event": webhook_event_dict(existing),
        }

    event = WebhookEvent(
        id=new_id("whe", 14),
        provider=normalized_provider,
        event_id=event_id,
        event_type=event_type,
        signature_valid=signature_valid,
        payload_hash=payload_hash,
        payload_json=sanitized,
        status="received" if signature_valid else "rejected",
        sequence_no=_sequence(payload),
        processed_at=None if signature_valid else utcnow(),
        error=None if signature_valid else "invalid_signature_or_timestamp",
    )
    db.add(event)
    db.flush()
    if not signature_valid:
        record_audit(
            db,
            trace_id=f"trc_{event.id}",
            action="webhook.rejected",
            object_type="webhook_event",
            object_id=event.id,
            actor_type="system",
            actor_id="webhook",
            actor_role="system",
            payload={
                "provider": normalized_provider,
                "event_id": event_id,
                "reason": "invalid_signature_or_timestamp",
                "business_state_changed": False,
            },
        )
        _raise_alert(
            db,
            severity="high",
            alert_type="webhook_signature_failure",
            source=f"webhook:{normalized_provider}",
            message="Webhook 签名或时间窗校验失败，请求已被拒绝且未改变任何业务状态。",
            evidence={"event_id": event_id, "provider": normalized_provider},
            idempotency=event.id,
        )
        return {
            "accepted": False,
            "duplicate": False,
            "status_code": 401,
            "error": "invalid_signature_or_timestamp",
            "event": webhook_event_dict(event),
        }
    record_audit(
        db,
        trace_id=f"trc_{event.id}",
        action="webhook.received",
        object_type="webhook_event",
        object_id=event.id,
        actor_type="system",
        actor_id="webhook",
        actor_role="system",
        payload={
            "provider": normalized_provider,
            "event_id": event_id,
            "event_type": event_type,
            "payload_hash": payload_hash,
            "signature_valid": True,
        },
    )
    return {
        "accepted": True,
        "duplicate": False,
        "status_code": 202,
        "event": webhook_event_dict(event),
    }


def _raise_alert(
    db: Session,
    *,
    severity: str,
    alert_type: str,
    source: str,
    message: str,
    evidence: dict[str, Any],
    idempotency: str,
) -> Alert:
    alert_id = "alt_" + hashlib.sha256(idempotency.encode("utf-8")).hexdigest()[:14]
    existing = db.get(Alert, alert_id)
    if existing:
        return existing
    alert = Alert(
        id=alert_id,
        severity=severity,
        type=alert_type,
        status="open",
        source=source,
        message=message,
        evidence_json=sanitize_payload(evidence),
    )
    db.add(alert)
    return alert


def _find_case_for_payment(db: Session, payment: Payment) -> Case | None:
    case_id = (payment.metadata_json or {}).get("case_id")
    if case_id:
        case = db.get(Case, case_id)
        if case:
            return case
    if payment.subscription_id:
        return db.scalar(
            select(Case)
            .where(Case.tags_json.is_not(None))
            .order_by(Case.created_at.desc())
            .limit(1)
        )
    return None


def _apply_payment_success(
    db: Session,
    payment: Payment,
    *,
    event: WebhookEvent,
) -> dict[str, Any]:
    if payment.status == "succeeded":
        return {"applied": False, "ignored": True, "reason": "already_succeeded"}
    if payment.status in {"failed", "abandoned", "cancelled"}:
        return {"applied": False, "ignored": True, "reason": "terminal_state_conflict"}
    meta = dict(payment.metadata_json or {})
    previous = payment.status
    payment.status = "succeeded"
    payment.captured_at = payment.captured_at or utcnow()
    payment.failure_code = None
    payment.failure_kind = None
    meta["three_ds_state"] = "success" if meta.get("three_ds_state") in {"requires_action", "challenge"} else meta.get("three_ds_state", "not_required")
    meta["last_webhook_event_id"] = event.event_id
    payment.metadata_json = meta
    invoice = db.get(Invoice, payment.invoice_id) if payment.invoice_id else None
    order = db.get(Order, payment.order_id)
    subscription = db.get(Subscription, payment.subscription_id) if payment.subscription_id else None
    if invoice:
        invoice.status = "paid"
    if order:
        order.status = "paid"
        order.fulfillment_status = "fulfilled"
        if order.fulfillment_count == 0:
            order.fulfillment_count = 1
    if subscription:
        subscription.status = "active"
        subscription.retry_count = 0
        subscription.next_retry_at = None
        renewal_start = (order.metadata_json or {}).get("renewal_period_start") if order else None
        renewal_end = (order.metadata_json or {}).get("renewal_period_end") if order else None
        if renewal_start:
            from datetime import datetime

            subscription.current_period_start = datetime.fromisoformat(renewal_start)
        if renewal_end:
            from datetime import datetime

            subscription.current_period_end = datetime.fromisoformat(renewal_end)
        sub_meta = dict(subscription.metadata_json or {})
        sub_meta["dunning_stopped"] = True
        subscription.metadata_json = sub_meta
    tax_minor = invoice.tax_minor if invoice else 0
    voucher_id, _, created = post_capture_voucher(
        db,
        payment=payment,
        tax_minor=tax_minor,
        reference_type="subscription_capture",
        memo=f"Verified webhook {event.event_id}",
    )
    simulator_operation = db.scalar(
        select(ProviderOperation).where(
            ProviderOperation.provider == "local_simulator",
            ProviderOperation.external_id == payment.provider_payment_id,
        )
    )
    if simulator_operation:
        simulator_operation.status = "succeeded"
    customer = db.get(Customer, payment.customer_id)
    if customer:
        simulate_email(
            db,
            case_id=meta.get("case_id"),
            recipient=customer.email,
            subject="Payment receipt",
            body=(
                f"We captured {payment.currency} {payment.amount_minor / 100:.2f} "
                f"for payment {payment.id}. This is a simulated receipt."
            ),
            idempotency_key=f"email:payment_success:{payment.id}",
        )
    return {
        "applied": True,
        "ignored": False,
        "reason": "payment_captured",
        "previous_status": previous,
        "voucher_id": voucher_id,
        "ledger_created": created,
    }


def _apply_payment_webhook(
    db: Session,
    *,
    event: WebhookEvent,
) -> dict[str, Any]:
    payload = event.payload_json or {}
    data = _event_data(payload)
    payment = None
    if data.get("payment_id"):
        payment = db.get(Payment, str(data["payment_id"]))
    if not payment and data.get("provider_payment_id"):
        payment = db.scalar(
            select(Payment).where(Payment.provider_payment_id == str(data["provider_payment_id"]))
        )
    if not payment:
        return {"applied": False, "ignored": True, "reason": "payment_not_found", "manual_review": True}
    if data.get("amount_minor") is not None and int(data["amount_minor"]) != payment.amount_minor:
        return {"applied": False, "ignored": True, "reason": "amount_mismatch", "manual_review": True}
    if data.get("currency") and str(data["currency"]).upper() != payment.currency:
        return {"applied": False, "ignored": True, "reason": "currency_mismatch", "manual_review": True}
    meta = dict(payment.metadata_json or {})
    three_ds_state = str(data.get("three_ds_state") or meta.get("three_ds_state") or "").lower()
    three_ds_confirmed = (
        data.get("three_ds_authenticated") is True
        or data.get("liability_shift") is True
        or three_ds_state == "success"
    )
    if (
        event.event_type == "payment.succeeded"
        and payment.status in {"requires_action", "challenge"}
        and not three_ds_confirmed
    ):
        return {
            "applied": False,
            "ignored": True,
            "reason": "three_ds_authentication_required",
            "manual_review": True,
        }
    last_seq = int(meta.get("last_webhook_sequence", 0))
    if event.sequence_no and event.sequence_no < last_seq:
        return {"applied": False, "ignored": True, "reason": "out_of_order_stale_event"}
    if payment.status in {"succeeded", "failed", "abandoned"} and event.event_type != "payment.succeeded":
        return {"applied": False, "ignored": True, "reason": "terminal_state_protection"}
    result: dict[str, Any]
    if event.event_type == "payment.succeeded":
        result = _apply_payment_success(db, payment, event=event)
    elif event.event_type == "payment.failed":
        if payment.status == "succeeded":
            result = {"applied": False, "ignored": True, "reason": "terminal_state_protection"}
        else:
            payment.status = "failed"
            payment.failure_code = str(data.get("code") or "payment_failed")
            payment.failure_kind = "permanent_decline" if data.get("permanent") else "temporary_decline"
            payment.captured_at = None
            meta["last_webhook_event_id"] = event.event_id
            payment.metadata_json = meta
            result = {"applied": True, "ignored": False, "reason": "payment_failed"}
    elif event.event_type == "payment.requires_action":
        if payment.status == "succeeded":
            result = {"applied": False, "ignored": True, "reason": "terminal_state_protection"}
        else:
            payment.status = "requires_action"
            payment.failure_kind = "needs_action"
            payment.failure_code = None
            payment.captured_at = None
            meta["three_ds_state"] = "requires_action"
            meta["challenge_id"] = data.get("challenge_id") or meta.get("challenge_id")
            meta["last_webhook_event_id"] = event.event_id
            payment.metadata_json = meta
            result = {"applied": True, "ignored": False, "reason": "requires_action"}
    else:
        result = {"applied": False, "ignored": True, "reason": "unsupported_event_for_payment"}
    if result.get("applied"):
        meta["last_webhook_sequence"] = max(last_seq, event.sequence_no)
        meta["last_webhook_event_id"] = event.event_id
        payment.metadata_json = meta
    return result


def _apply_refund_webhook(
    db: Session,
    *,
    event: WebhookEvent,
) -> dict[str, Any]:
    payload = event.payload_json or {}
    data = _event_data(payload)
    refund = None
    if data.get("refund_id"):
        refund = db.get(Refund, str(data["refund_id"]))
    if not refund and data.get("provider_refund_id"):
        refund = db.scalar(
            select(Refund).where(Refund.provider_refund_id == str(data["provider_refund_id"]))
        )
    if not refund:
        return {"applied": False, "ignored": True, "reason": "refund_not_found", "manual_review": True}
    if data.get("amount_minor") is not None and int(data["amount_minor"]) != refund.amount_minor:
        return {"applied": False, "ignored": True, "reason": "amount_mismatch", "manual_review": True}
    if data.get("currency") and str(data["currency"]).upper() != refund.currency:
        return {"applied": False, "ignored": True, "reason": "currency_mismatch", "manual_review": True}
    metadata = dict(refund.metadata_json or {})
    last_seq = int(metadata.get("last_webhook_sequence", 0))
    if event.sequence_no and event.sequence_no < last_seq:
        return {"applied": False, "ignored": True, "reason": "out_of_order_stale_event"}
    result = apply_refund_webhook_status(
        db,
        refund=refund,
        event_type=event.event_type,
        event_id=event.event_id,
        event_payload=data,
    )
    if result.get("applied"):
        metadata = dict(refund.metadata_json or {})
        metadata["last_webhook_sequence"] = max(last_seq, event.sequence_no)
        metadata["last_webhook_event_id"] = event.event_id
        refund.metadata_json = metadata
    return result


def _sync_case_after_refund_event(
    db: Session,
    *,
    refund: Refund,
    processing: dict[str, Any],
    event: WebhookEvent,
) -> str | None:
    case_id = (refund.metadata_json or {}).get("case_id")
    if not case_id:
        return None
    case = db.get(Case, case_id)
    if not case:
        return None
    current = case.status
    if processing.get("applied") and processing.get("current_status") == "succeeded":
        if current == "QUERYING_OUTCOME":
            transition_case(
                db,
                case,
                to_status="RECONCILING",
                actor_id="webhook",
                actor_role="system",
                reason=f"Verified webhook {event.event_id} confirmed refund completion",
                metadata={"refund_id": refund.id, "event_id": event.event_id},
            )
            current = "RECONCILING"
        if current == "RECONCILING":
            transition_case(
                db,
                case,
                to_status="RESOLVED",
                actor_id="webhook",
                actor_role="system",
                reason="Refund settled and ledger reconciled from verified webhook",
                metadata={"refund_id": refund.id, "event_id": event.event_id},
            )
            return "RESOLVED"
    elif processing.get("applied") and processing.get("current_status") == "failed":
        if current in {"EXECUTING", "QUERYING_OUTCOME", "RECONCILING"}:
            transition_case(
                db,
                case,
                to_status="MANUAL_REVIEW",
                actor_id="webhook",
                actor_role="system",
                reason=f"Refund failed in verified webhook {event.event_id}; manual review required",
                metadata={"refund_id": refund.id, "event_id": event.event_id},
            )
            return "MANUAL_REVIEW"
    return current


def process_webhook_event(db: Session, event_id: str) -> dict[str, Any]:
    event = db.get(WebhookEvent, event_id)
    if not event:
        raise DomainNotFoundError(f"Webhook 事件不存在：{event_id}")
    if event.status in {"processed", "ignored_out_of_order", "rejected_conflict", "ignored_unknown", "duplicate"}:
        return {
            "event": webhook_event_dict(event),
            "processing": {"applied": False, "ignored": True, "reason": event.status},
        }
    if not event.signature_valid:
        event.status = "rejected"
        event.processed_at = utcnow()
        return {
            "event": webhook_event_dict(event),
            "processing": {"applied": False, "ignored": True, "reason": "invalid_signature"},
        }
    job = enqueue_job(
        db,
        kind="webhook.process",
        payload={"event_id": event.id, "provider": event.provider, "event_type": event.event_type},
        idempotency_key=f"webhook:{event.id}",
        max_attempts=3,
    )
    job.attempts += 1
    try:
        if event.event_type in PAYMENT_EVENTS:
            processing = _apply_payment_webhook(db, event=event)
        elif event.event_type in REFUND_EVENTS:
            payload = event.payload_json or {}
            data = _event_data(payload)
            refund = None
            if data.get("refund_id"):
                refund = db.get(Refund, str(data["refund_id"]))
            if not refund and data.get("provider_refund_id"):
                refund = db.scalar(
                    select(Refund).where(
                        Refund.provider_refund_id == str(data["provider_refund_id"])
                    )
                )
            processing = _apply_refund_webhook(db, event=event)
            if refund:
                processing["case_status"] = _sync_case_after_refund_event(
                    db, refund=refund, processing=processing, event=event
                )
        elif event.event_type == "dispute.opened":
            data = _event_data(event.payload_json or {})
            payment = None
            if data.get("payment_id"):
                payment = db.get(Payment, str(data["payment_id"]))
            if not payment and data.get("provider_payment_id"):
                payment = db.scalar(
                    select(Payment).where(
                        Payment.provider_payment_id == str(data["provider_payment_id"])
                    )
                )
            if not payment:
                processing = {
                    "applied": False,
                    "ignored": True,
                    "reason": "payment_not_found",
                    "manual_review": True,
                }
            else:
                dispute = open_dispute_from_webhook(
                    db,
                    payment=payment,
                    provider_dispute_id=str(
                        data.get("provider_dispute_id") or data.get("dispute_id") or event.event_id
                    ),
                    amount_minor=int(data.get("amount_minor", payment.amount_minor)),
                    currency=str(data.get("currency", payment.currency)),
                    reason_code=str(data.get("reason_code", "unspecified")),
                    event_id=event.event_id,
                )
                processing = {
                    "applied": True,
                    "ignored": False,
                    "reason": "dispute_opened",
                    "dispute_id": dispute.id,
                }
        elif event.event_type in {"dispute.won", "dispute.lost"}:
            data = _event_data(event.payload_json or {})
            dispute = None
            if data.get("dispute_id"):
                dispute = db.get(Dispute, str(data["dispute_id"]))
            if not dispute and data.get("provider_dispute_id"):
                dispute = db.scalar(
                    select(Dispute).where(
                        Dispute.provider_dispute_id == str(data["provider_dispute_id"])
                    )
                )
            if not dispute:
                processing = {
                    "applied": False,
                    "ignored": True,
                    "reason": "dispute_not_found",
                    "manual_review": True,
                }
            else:
                outcome = event.event_type.split(".", 1)[1]
                _, voucher_id = apply_dispute_outcome(
                    db,
                    dispute_id=dispute.id,
                    outcome=outcome,
                    note=f"Verified simulated webhook {event.event_id}",
                    actor_id="webhook",
                    actor_role="system",
                    simulated_event_id=event.event_id,
                )
                processing = {
                    "applied": True,
                    "ignored": False,
                    "reason": f"dispute_{outcome}",
                    "dispute_id": dispute.id,
                    "voucher_id": voucher_id,
                }
        else:
            processing = {
                "applied": False,
                "ignored": True,
                "reason": "unknown_event_type",
                "manual_review": True,
            }

        if processing.get("reason") in {
            "amount_mismatch",
            "currency_mismatch",
            "payment_not_found",
            "refund_not_found",
            "dispute_not_found",
        }:
            event.status = "rejected_conflict"
            event.error = processing["reason"]
            _raise_alert(
                db,
                severity="high",
                alert_type="webhook_conflict",
                source=f"webhook:{event.provider}",
                message=f"Webhook {event.event_type} 触发人工核查：{processing['reason']}，未改变金额或退款状态。",
                evidence={
                    "event_id": event.event_id,
                    "event_type": event.event_type,
                    "reason": processing["reason"],
                },
                idempotency=event.id,
            )
        elif processing.get("ignored"):
            reason = str(processing.get("reason", "ignored"))
            if reason in {
                "terminal_state_protection",
                "already_succeeded",
                "out_of_order_stale_event",
            }:
                event.status = "ignored_out_of_order"
                event.error = reason
                _raise_alert(
                    db,
                    severity="medium",
                    alert_type="webhook_out_of_order",
                    source=f"webhook:{event.provider}",
                    message=f"检测到旧状态或重复回调（{reason}），系统已忽略且未回退成功状态。",
                    evidence={
                        "event_id": event.event_id,
                        "event_type": event.event_type,
                        "reason": reason,
                        "sequence_no": event.sequence_no,
                    },
                    idempotency=event.id,
                )
            elif reason == "unknown_event_type" or reason == "unsupported_event_for_refund":
                event.status = "ignored_unknown"
                event.error = reason
            else:
                event.status = "processed"
                event.error = reason
        else:
            event.status = "processed"
            event.error = None
            if processing.get("reason") == "payment_captured":
                persist_outbox(
                    db,
                    aggregate_type="payment",
                    aggregate_id=str(processing.get("payment_id", event.event_id)),
                    event_type="payment.captured",
                    payload={"event_id": event.event_id, "processing": processing},
                    idempotency_key=f"outbox:payment_captured:{event.id}",
                )
        event.processed_at = utcnow()
        job.status = "completed"
        job.last_error = None
        record_trace(
            db,
            trace_id=f"trc_{event.id}",
            agent_name="webhook-worker",
            tool_name="webhook.process",
            status="ok",
            input_summary={
                "provider": event.provider,
                "event_id": event.event_id,
                "event_type": event.event_type,
                "sequence_no": event.sequence_no,
            },
            output_summary=processing,
            duration_ms=9,
        )
        record_audit(
            db,
            trace_id=f"trc_{event.id}",
            action="webhook.processed",
            object_type="webhook_event",
            object_id=event.id,
            actor_type="system",
            actor_id="webhook-worker",
            actor_role="system",
            payload={
                "event_id": event.event_id,
                "event_type": event.event_type,
                "status": event.status,
                "processing": processing,
            },
        )
        return {"event": webhook_event_dict(event), "processing": processing}
    except DomainError as exc:
        event.status = "rejected_conflict"
        event.error = exc.code
        event.processed_at = utcnow()
        job.status = "failed"
        job.last_error = exc.message
        _raise_alert(
            db,
            severity="high",
            alert_type="webhook_conflict",
            source=f"webhook:{event.provider}",
            message=f"Webhook {event.event_type} 触发人工核查：{exc.code}，未改变金额或退款状态。",
            evidence={
                "event_id": event.event_id,
                "event_type": event.event_type,
                "reason": exc.code,
                "message": exc.message,
            },
            idempotency=event.id,
        )
        return {
            "event": webhook_event_dict(event),
            "processing": {
                "applied": False,
                "ignored": True,
                "reason": exc.code,
                "manual_review": True,
            },
        }
    except Exception as exc:  # retryable infrastructure boundary
        job.last_error = str(exc)
        if job.attempts >= job.max_attempts:
            job.status = "dead_letter"
            event.status = "dead_letter"
            event.error = str(exc)
            event.processed_at = utcnow()
            _raise_alert(
                db,
                severity="high",
                alert_type="webhook_dead_letter",
                source=f"webhook:{event.provider}",
                message="Webhook 重试达到上限，已进入死信队列。",
                evidence={"event_id": event.event_id, "error": str(exc), "attempts": job.attempts},
                idempotency=f"{event.id}:dead",
            )
        else:
            job.status = "queued"
            event.status = "retry_queued"
            event.error = str(exc)
        return {
            "event": webhook_event_dict(event),
            "processing": {
                "applied": False,
                "ignored": False,
                "reason": "retryable_error",
                "attempt": job.attempts,
            },
        }


def process_pending_webhooks(db: Session) -> list[dict[str, Any]]:
    events = list(
        db.scalars(
            select(WebhookEvent)
            .where(WebhookEvent.status.in_(["received", "retry_queued"]))
            .order_by(WebhookEvent.created_at.asc())
        )
    )
    results = []
    for event in events:
        results.append(process_webhook_event(db, event.id))
    return results
