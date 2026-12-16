from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ..models import AuditEvent, Case, Payment, ProviderOperation, Refund, utcnow
from ..providers import LocalSimulator, ProviderError, ProviderTimeout
from ..services.audit import (
    lock_for,
    new_id,
    persist_outbox,
    record_audit,
    record_trace,
    utc_iso,
)
from .errors import (
    DomainConflictError,
    DomainNotFoundError,
    DomainValidationError,
    IdempotencyConflictError,
    RefundLimitError,
)
from .ledger import post_refund_voucher


CAPTURED_STATUSES = {"succeeded", "captured"}
RESERVING_STATUSES = {"pending", "processing", "unknown", "succeeded"}


def request_digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def reserved_refund_minor(
    db: Session,
    payment_id: str,
    *,
    exclude_refund_id: str | None = None,
) -> int:
    query = select(func.coalesce(func.sum(Refund.amount_minor), 0)).where(
        Refund.payment_id == payment_id,
        Refund.status.in_(RESERVING_STATUSES),
    )
    if exclude_refund_id:
        query = query.where(Refund.id != exclude_refund_id)
    return int(db.scalar(query) or 0)


def lock_payment_row(db: Session, payment_id: str) -> None:
    """Serialize refund reservations across sessions.

    PostgreSQL takes an explicit row lock. SQLite has no row-level locks, so a
    no-op write is issued first to acquire the database write lock; the lock is
    held until the surrounding transaction commits.
    """
    dialect = db.bind.dialect.name if db.bind is not None else ""
    if dialect == "postgresql":
        db.execute(select(Payment.id).where(Payment.id == payment_id).with_for_update())
    elif dialect == "sqlite":
        db.execute(
            text("UPDATE payments SET updated_at = updated_at WHERE id = :payment_id"),
            {"payment_id": payment_id},
        )


def refundable_amount_minor(db: Session, payment: Payment) -> int:
    if payment.status not in CAPTURED_STATUSES or payment.captured_at is None:
        return 0
    return max(0, payment.amount_minor - reserved_refund_minor(db, payment.id))


def build_refund_quote(
    db: Session,
    *,
    payment_id: str,
    amount_minor: int,
    currency: str,
    fee_minor: int = 0,
    fee_bearer: str = "merchant",
) -> dict[str, Any]:
    payment = db.get(Payment, payment_id)
    if not payment:
        raise DomainNotFoundError(f"支付单不存在：{payment_id}")
    normalized_currency = (currency or "").upper()
    if normalized_currency != payment.currency:
        raise DomainValidationError(
            f"退款币种必须与原支付一致：{payment.currency}",
            code="currency_mismatch",
        )
    if payment.status not in CAPTURED_STATUSES or payment.captured_at is None:
        raise DomainValidationError("未捕获或未成功的支付不能退款", code="payment_not_captured")
    if not isinstance(amount_minor, int) or isinstance(amount_minor, bool) or amount_minor <= 0:
        raise DomainValidationError("退款金额必须为正整数最小货币单位")
    if fee_minor < 0 or fee_minor > amount_minor:
        raise DomainValidationError("退款手续费不合法")
    available = refundable_amount_minor(db, payment)
    if amount_minor > available:
        raise RefundLimitError(
            f"退款金额 {amount_minor} 超过可退额度 {available}",
            details={
                "requested_minor": amount_minor,
                "refundable_minor": available,
                "currency": payment.currency,
            },
        )
    customer_receives = amount_minor if fee_bearer == "merchant" else amount_minor - fee_minor
    return {
        "payment_id": payment.id,
        "order_id": payment.order_id,
        "amount_minor": amount_minor,
        "currency": payment.currency,
        "captured_minor": payment.amount_minor,
        "reserved_minor": reserved_refund_minor(db, payment.id),
        "refundable_before_minor": available,
        "fee_minor": fee_minor,
        "fee_bearer": fee_bearer,
        "customer_receives_minor": max(0, customer_receives),
        "destination": "original_payment_method",
        "destination_token": f"original:{payment.provider_payment_id}",
        "quote_version": "refund-quote-v1",
    }


def create_refund(
    db: Session,
    *,
    payment_id: str,
    amount_minor: int,
    currency: str,
    reason: str,
    idempotency_key: str,
    approved_by: str | None = None,
    fee_minor: int = 0,
    fee_bearer: str = "merchant",
    quote_version: str = "refund-quote-v1",
    trace_id: str | None = None,
    case_id: str | None = None,
    actor_id: str = "system",
    actor_role: str = "system",
) -> tuple[Refund, bool]:
    if not (idempotency_key or "").strip():
        raise DomainValidationError("退款写操作必须提供幂等键")
    if not (reason or "").strip():
        raise DomainValidationError("退款原因不能为空")
    payment = db.get(Payment, payment_id)
    if not payment:
        raise DomainNotFoundError(f"支付单不存在：{payment_id}")
    payload = {
        "payment_id": payment_id,
        "amount_minor": amount_minor,
        "currency": (currency or "").upper(),
        "reason": reason.strip(),
        "destination": "original_payment_method",
        "fee_minor": fee_minor,
        "fee_bearer": fee_bearer,
        "quote_version": quote_version,
    }
    digest = request_digest(payload)
    existing = db.scalar(
        select(Refund).where(Refund.idempotency_key == idempotency_key)
    )
    if existing:
        if existing.request_hash != digest:
            raise IdempotencyConflictError(
                "相同幂等键对应了不同退款参数",
                details={"idempotency_key": idempotency_key},
            )
        return existing, True

    with lock_for(f"payment:{payment_id}"):
        lock_payment_row(db, payment.id)
        db.expire(payment)
        reserved_before = reserved_refund_minor(db, payment.id)
        if reserved_before + amount_minor > payment.amount_minor:
            raise RefundLimitError(
                f"退款金额 {amount_minor} 超过可退额度 {max(0, payment.amount_minor - reserved_before)}",
                details={
                    "requested_minor": amount_minor,
                    "refundable_minor": max(0, payment.amount_minor - reserved_before),
                },
            )
        existing = db.scalar(
            select(Refund).where(Refund.idempotency_key == idempotency_key)
        )
        if existing:
            if existing.request_hash != digest:
                raise IdempotencyConflictError(
                    "相同幂等键对应了不同退款参数",
                    details={"idempotency_key": idempotency_key},
                )
            return existing, True
        build_refund_quote(
            db,
            payment_id=payment_id,
            amount_minor=amount_minor,
            currency=currency,
            fee_minor=fee_minor,
            fee_bearer=fee_bearer,
        )
        refund_id = "rf_" + hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:14]
        refund = Refund(
            id=refund_id,
            payment_id=payment_id,
            provider=payment.provider,
            provider_refund_id=None,
            amount_minor=amount_minor,
            currency=payment.currency,
            status="pending",
            idempotency_key=idempotency_key,
            request_hash=digest,
            reason=reason.strip(),
            quote_version=quote_version,
            approved_by=approved_by,
            metadata_json={
                "destination": "original_payment_method",
                "fee_minor": fee_minor,
                "fee_bearer": fee_bearer,
                "case_id": case_id,
                "request": payload,
                "ledger_voucher_id": None,
            },
        )
        db.add(refund)
        db.flush()
        record_audit(
            db,
            trace_id=trace_id or f"trc_{refund.id}",
            case_id=case_id,
            action="refund.intent_persisted",
            object_type="refund",
            object_id=refund.id,
            actor_type="human" if actor_role not in {"agent", "system"} else actor_role,
            actor_id=actor_id,
            actor_role=actor_role,
            payload={
                "payment_id": payment.id,
                "amount_minor": refund.amount_minor,
                "currency": refund.currency,
                "idempotency_key": refund.idempotency_key,
            },
        )
        return refund, False


def _mark_refund_success(
    db: Session,
    refund: Refund,
    *,
    trace_id: str | None = None,
    case_id: str | None = None,
    actor_id: str = "system",
    actor_role: str = "system",
    memo: str = "",
) -> tuple[Refund, bool]:
    changed = False
    if refund.status != "succeeded":
        refund.status = "succeeded"
        changed = True
    voucher_id, _, created = post_refund_voucher(db, refund=refund, memo=memo)
    metadata = dict(refund.metadata_json or {})
    metadata["ledger_voucher_id"] = voucher_id
    metadata["settled_at"] = utc_iso()
    refund.metadata_json = metadata
    if changed or created:
        record_audit(
            db,
            trace_id=trace_id or f"trc_{refund.id}",
            case_id=case_id or metadata.get("case_id"),
            action="refund.succeeded",
            object_type="refund",
            object_id=refund.id,
            actor_type="human" if actor_role not in {"agent", "system"} else actor_role,
            actor_id=actor_id,
            actor_role=actor_role,
            payload={
                "payment_id": refund.payment_id,
                "amount_minor": refund.amount_minor,
                "currency": refund.currency,
                "provider_refund_id": refund.provider_refund_id,
                "voucher_id": voucher_id,
                "ledger_created": created,
            },
        )
        persist_outbox(
            db,
            aggregate_type="refund",
            aggregate_id=refund.id,
            event_type="refund.succeeded",
            payload={
                "refund_id": refund.id,
                "payment_id": refund.payment_id,
                "amount_minor": refund.amount_minor,
                "currency": refund.currency,
            },
            idempotency_key=f"outbox:refund_succeeded:{refund.id}",
        )
        record_trace(
            db,
            trace_id=trace_id or f"trc_{refund.id}",
            case_id=case_id or metadata.get("case_id"),
            agent_name="refund-executor",
            tool_name="ledger.post_refund_voucher",
            status="ok",
            input_summary={"refund_id": refund.id, "voucher_id": voucher_id},
            output_summary={"created": created, "balanced": True},
            duration_ms=4,
        )
    return refund, changed or created


def submit_refund(
    db: Session,
    refund: Refund,
    *,
    fault_type: str | None = None,
    trace_id: str | None = None,
    case_id: str | None = None,
    actor_id: str = "agent",
    actor_role: str = "agent",
) -> dict[str, Any]:
    metadata = dict(refund.metadata_json or {})
    if refund.status in {"succeeded", "failed", "cancelled"}:
        return {
            "refund": refund,
            "status": refund.status,
            "needs_query": False,
            "idempotent_replay": True,
            "external_status": refund.status,
        }
    if refund.status in {"processing", "unknown"} and refund.provider_refund_id:
        result = query_refund_outcome(
            db,
            refund,
            trace_id=trace_id,
            case_id=case_id,
            actor_id=actor_id,
            actor_role=actor_role,
        )
        result["idempotent_replay"] = True
        return result

    with lock_for(f"refund:{refund.id}"):
        fresh = db.get(Refund, refund.id)
        if not fresh:
            raise DomainNotFoundError(f"退款单不存在：{refund.id}")
        refund = fresh
        metadata = dict(refund.metadata_json or {})
        if refund.status in {"succeeded", "failed", "cancelled"}:
            return {
                "refund": refund,
                "status": refund.status,
                "needs_query": False,
                "idempotent_replay": True,
                "external_status": refund.status,
            }
        if refund.status in {"processing", "unknown"} and refund.provider_refund_id:
            result = query_refund_outcome(
                db,
                refund,
                trace_id=trace_id,
                case_id=case_id,
                actor_id=actor_id,
                actor_role=actor_role,
            )
            result["idempotent_replay"] = True
            return result

        payment = db.get(Payment, refund.payment_id)
        if not payment:
            raise DomainNotFoundError(f"支付单不存在：{refund.payment_id}")
        if payment.status not in CAPTURED_STATUSES or payment.captured_at is None:
            raise DomainValidationError("未捕获或未成功的支付不能退款", code="payment_not_captured")
        if refund.currency != payment.currency:
            raise DomainValidationError("退款币种与原支付不一致", code="currency_mismatch")
        if refund.amount_minor <= 0 or refund.amount_minor > payment.amount_minor:
            raise RefundLimitError("退款金额超过已捕获金额")
        # Already pending refund reserves its own amount once; verify other reservations do not exceed capacity.
        other_reserved = reserved_refund_minor(db, payment.id, exclude_refund_id=refund.id)
        if payment.amount_minor - other_reserved < refund.amount_minor:
            refund.status = "failed"
            metadata["failure_kind"] = "invalid_request"
            metadata["failure_code"] = "refund_limit_race"
            refund.metadata_json = metadata
            raise RefundLimitError("并发退款校验失败，可退额度不足")

        simulator = LocalSimulator(secret="local-demo-webhook-secret")
        normalized_fault = (fault_type or "").strip().lower()
        outcome = "failed" if normalized_fault == "provider_permanent_decline" else "succeeded"
        try:
            channel_result = simulator.create_refund(
                db=db,
                payment_id=payment.id,
                amount_minor=refund.amount_minor,
                currency=refund.currency,
                idempotency_key=refund.idempotency_key,
                outcome=outcome,
                reason=refund.reason,
                case_id=case_id,
            )
        except ProviderTimeout as exc:
            refund.status = "unknown"
            metadata.update(
                {
                    "provider_status": "succeeded",
                    "failure_kind": exc.kind,
                    "failure_code": exc.code,
                    "response_timeout": True,
                }
            )
            refund.metadata_json = metadata
            record_audit(
                db,
                trace_id=trace_id or f"trc_{refund.id}",
                case_id=case_id,
                action="refund.response_timeout",
                object_type="refund",
                object_id=refund.id,
                actor_type="agent",
                actor_id=actor_id,
                actor_role=actor_role,
                payload={"provider": refund.provider, "must_query_before_retry": True},
            )
            return {
                "refund": refund,
                "status": "unknown",
                "needs_query": True,
                "idempotent_replay": False,
                "external_status": "unknown",
            }
        except ProviderError as exc:
            refund.status = "failed"
            metadata.update(
                {
                    "failure_kind": exc.kind,
                    "failure_code": exc.code,
                    "provider_error": exc.as_dict(),
                }
            )
            refund.metadata_json = metadata
            return {
                "refund": refund,
                "status": "failed",
                "needs_query": False,
                "idempotent_replay": False,
                "external_status": "failed",
            }

        refund.provider_refund_id = channel_result.external_id
        metadata["provider_status"] = channel_result.status
        metadata["provider_operation"] = channel_result.raw

        if normalized_fault == "provider_permanent_decline":
            refund.status = "failed"
            metadata.update(
                {
                    "failure_kind": "permanent_decline",
                    "failure_code": "provider_permanent_decline",
                    "retry_forbidden": True,
                }
            )
            refund.metadata_json = metadata
            record_audit(
                db,
                trace_id=trace_id or f"trc_{refund.id}",
                case_id=case_id,
                action="refund.permanent_decline",
                object_type="refund",
                object_id=refund.id,
                actor_type="agent",
                actor_id=actor_id,
                actor_role=actor_role,
                payload={"retry_forbidden": True, "provider": refund.provider},
            )
            return {
                "refund": refund,
                "status": "failed",
                "needs_query": False,
                "idempotent_replay": False,
                "external_status": channel_result.status,
            }

        if normalized_fault == "response_timeout":
            refund.status = "unknown"
            metadata.update(
                {
                    "response_timeout": True,
                    "failure_code": "response_timeout",
                    "failure_kind": "unknown",
                    "accepted_before_timeout": channel_result.status == "succeeded",
                }
            )
            refund.metadata_json = metadata
            record_audit(
                db,
                trace_id=trace_id or f"trc_{refund.id}",
                case_id=case_id,
                action="refund.response_timeout",
                object_type="refund",
                object_id=refund.id,
                actor_type="agent",
                actor_id=actor_id,
                actor_role=actor_role,
                payload={
                    "provider_refund_id": refund.provider_refund_id,
                    "must_query_before_retry": True,
                },
            )
            return {
                "refund": refund,
                "status": "unknown",
                "needs_query": True,
                "idempotent_replay": False,
                "external_status": "unknown",
            }

        if normalized_fault == "webhook_lost":
            refund.status = "processing"
            metadata.update(
                {
                    "webhook_lost": True,
                    "provider_status": channel_result.status,
                    "note": "Channel accepted refund; local callback is missing and must be discovered by query or reconciliation.",
                }
            )
            refund.metadata_json = metadata
            record_audit(
                db,
                trace_id=trace_id or f"trc_{refund.id}",
                case_id=case_id,
                action="refund.awaiting_callback",
                object_type="refund",
                object_id=refund.id,
                actor_type="agent",
                actor_id=actor_id,
                actor_role=actor_role,
                payload={
                    "provider_refund_id": refund.provider_refund_id,
                    "webhook_lost": True,
                    "query_or_reconciliation_required": True,
                },
            )
            return {
                "refund": refund,
                "status": "processing",
                "needs_query": True,
                "idempotent_replay": False,
                "external_status": "accepted",
            }

        refund.metadata_json = metadata
        _mark_refund_success(
            db,
            refund,
            trace_id=trace_id,
            case_id=case_id,
            actor_id=actor_id,
            actor_role=actor_role,
        )
        return {
            "refund": refund,
            "status": refund.status,
            "needs_query": False,
            "idempotent_replay": False,
            "external_status": channel_result.status,
        }


def query_refund_outcome(
    db: Session,
    refund: Refund,
    *,
    trace_id: str | None = None,
    case_id: str | None = None,
    actor_id: str = "agent",
    actor_role: str = "agent",
) -> dict[str, Any]:
    if refund.status == "succeeded":
        return {
            "refund": refund,
            "status": "succeeded",
            "needs_query": False,
            "external_status": "succeeded",
        }
    if not refund.provider_refund_id:
        return {
            "refund": refund,
            "status": refund.status,
            "needs_query": True,
            "external_status": "not_found",
        }
    simulator = LocalSimulator(secret="local-demo-webhook-secret")
    try:
        result = simulator.query_refund(refund.provider_refund_id, db=db)
    except ProviderError as exc:
        metadata = dict(refund.metadata_json or {})
        metadata["last_query_error"] = exc.as_dict()
        refund.metadata_json = metadata
        return {
            "refund": refund,
            "status": refund.status,
            "needs_query": True,
            "external_status": "not_found",
        }

    metadata = dict(refund.metadata_json or {})
    metadata["last_queried_at"] = utc_iso()
    metadata["queried_external_status"] = result.status
    refund.metadata_json = metadata
    record_trace(
        db,
        trace_id=trace_id or f"trc_{refund.id}",
        case_id=case_id,
        agent_name="refund-recovery",
        tool_name="provider.query_refund",
        status="ok",
        input_summary={
            "provider_refund_id": refund.provider_refund_id,
            "idempotency_key": refund.idempotency_key,
        },
        output_summary={"external_status": result.status},
        duration_ms=12,
    )
    if result.status == "succeeded":
        if refund.status in {"pending", "processing", "unknown"}:
            refund.provider_refund_id = refund.provider_refund_id or result.external_id
            _mark_refund_success(
                db,
                refund,
                trace_id=trace_id,
                case_id=case_id,
                actor_id=actor_id,
                actor_role=actor_role,
                memo="Recovered by querying the original channel operation",
            )
        return {
            "refund": refund,
            "status": "succeeded",
            "needs_query": False,
            "external_status": result.status,
        }
    if result.status == "failed":
        if refund.status in {"pending", "processing", "unknown"}:
            refund.status = "failed"
        metadata = dict(refund.metadata_json or {})
        metadata["failure_kind"] = "permanent_decline"
        metadata["failure_code"] = "provider_reported_failed"
        refund.metadata_json = metadata
        return {
            "refund": refund,
            "status": "failed",
            "needs_query": False,
            "external_status": result.status,
        }
    return {
        "refund": refund,
        "status": refund.status,
        "needs_query": True,
        "external_status": result.status,
    }


def apply_refund_webhook_status(
    db: Session,
    *,
    refund: Refund,
    event_type: str,
    event_id: str,
    event_payload: dict[str, Any],
) -> dict[str, Any]:
    if refund.status == "succeeded" and event_type != "refund.succeeded":
        return {
            "applied": False,
            "ignored": True,
            "reason": "terminal_state_protection",
            "current_status": refund.status,
        }
    if event_type == "refund.succeeded":
        if refund.status == "failed":
            return {
                "applied": False,
                "ignored": True,
                "reason": "terminal_state_conflict",
                "current_status": refund.status,
            }
        metadata = dict(refund.metadata_json or {})
        metadata.setdefault("webhook_events", []).append(event_id)
        refund.metadata_json = metadata
        if refund.status != "succeeded":
            _mark_refund_success(
                db,
                refund,
                trace_id=refund.metadata_json.get("case_id"),
                actor_id="system",
                actor_role="system",
                memo=f"Applied verified webhook {event_id}",
            )
            return {
                "applied": True,
                "ignored": False,
                "reason": "refund_succeeded",
                "current_status": refund.status,
            }
        return {
            "applied": False,
            "ignored": True,
            "reason": "already_succeeded",
            "current_status": refund.status,
        }
    if event_type == "refund.failed":
        if refund.status not in {"pending", "processing", "unknown"}:
            return {
                "applied": False,
                "ignored": True,
                "reason": "terminal_state_protection",
                "current_status": refund.status,
            }
        refund.status = "failed"
        metadata = dict(refund.metadata_json or {})
        metadata["failure_kind"] = "permanent_decline"
        metadata["failure_code"] = "provider_webhook_failed"
        metadata["webhook_events"] = list(metadata.get("webhook_events", [])) + [event_id]
        refund.metadata_json = metadata
        record_audit(
            db,
            trace_id=refund.metadata_json.get("case_id") or f"trc_{refund.id}",
            case_id=refund.metadata_json.get("case_id"),
            action="refund.failed",
            object_type="refund",
            object_id=refund.id,
            actor_type="system",
            actor_id="webhook",
            actor_role="system",
            payload={"event_id": event_id, "event_type": event_type},
        )
        return {
            "applied": True,
            "ignored": False,
            "reason": "refund_failed",
            "current_status": refund.status,
        }
    if event_type in {"refund.processing", "refund.updated"} and refund.status == "settled":
        return {
            "applied": False,
            "ignored": True,
            "reason": "terminal_state_protection",
            "current_status": refund.status,
        }
    if refund.status == "succeeded":
        return {
            "applied": False,
            "ignored": True,
            "reason": "terminal_state_protection",
            "current_status": refund.status,
        }
    if event_type in {"refund.processing", "refund.updated"} and refund.status in {
        "pending",
        "processing",
        "unknown",
    }:
        refund.status = "processing"
        return {
            "applied": True,
            "ignored": False,
            "reason": "processing",
            "current_status": refund.status,
        }
    return {
        "applied": False,
        "ignored": True,
        "reason": "unsupported_event_for_refund",
        "current_status": refund.status,
    }


def refund_dict(db: Session, refund: Refund) -> dict[str, Any]:
    payment = db.get(Payment, refund.payment_id)
    metadata = refund.metadata_json or {}
    return {
        "id": refund.id,
        "payment_id": refund.payment_id,
        "order_id": payment.order_id if payment else None,
        "customer_id": payment.customer_id if payment else None,
        "provider": refund.provider,
        "provider_refund_id": refund.provider_refund_id,
        "amount_minor": refund.amount_minor,
        "currency": refund.currency,
        "status": refund.status,
        "idempotency_key": refund.idempotency_key,
        "request_hash": refund.request_hash,
        "reason": refund.reason,
        "quote_version": refund.quote_version,
        "approved_by": refund.approved_by,
        "destination": metadata.get("destination", "original_payment_method"),
        "fee_minor": metadata.get("fee_minor", 0),
        "fee_bearer": metadata.get("fee_bearer", "merchant"),
        "case_id": metadata.get("case_id"),
        "voucher_id": metadata.get("ledger_voucher_id"),
        "failure_code": metadata.get("failure_code"),
        "failure_kind": metadata.get("failure_kind"),
        "metadata": metadata,
        "created_at": utc_iso(refund.created_at),
        "updated_at": utc_iso(refund.updated_at),
    }
