from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    Customer,
    Invoice,
    Job,
    Order,
    Payment,
    Refund,
    Subscription,
    TaxRule,
    utcnow,
)
from ..providers import LocalSimulator, ProviderError
from ..services.audit import (
    enqueue_job,
    lock_for,
    new_id,
    persist_outbox,
    record_audit,
    record_trace,
    simulate_email,
    utc_iso,
)
from .errors import DomainConflictError, DomainNotFoundError, DomainValidationError
from .ledger import add_voucher, post_capture_voucher
from .refunds import refundable_amount_minor


PLAN_CATALOG: dict[str, dict[str, Any]] = {
    "starter_monthly": {
        "plan_name": "Starter Monthly",
        "amount_minor": 2900,
        "billing_cycle": "month",
    },
    "growth_monthly": {
        "plan_name": "Growth Monthly",
        "amount_minor": 7900,
        "billing_cycle": "month",
    },
    "pro_annual": {"plan_name": "Pro Annual", "amount_minor": 5900, "billing_cycle": "year"},
    "enterprise_annual": {
        "plan_name": "Enterprise Annual",
        "amount_minor": 12000,
        "billing_cycle": "year",
    },
    "api_scale_annual": {
        "plan_name": "API Scale Annual",
        "amount_minor": 18750,
        "billing_cycle": "year",
    },
    "risk_ops_annual": {
        "plan_name": "Risk Operations Annual",
        "amount_minor": 90000,
        "billing_cycle": "year",
    },
}

DUNNING_MAX_ATTEMPTS = 3
DUNNING_BACKOFF_HOURS = (24, 48)
DUNNING_TEMPORARY_FAULTS = {
    "temporary_decline",
    "temporary_error",
    "renewal_temporary_failure",
}


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _dunning_delay(attempt: int) -> timedelta:
    index = min(max(attempt - 1, 0), len(DUNNING_BACKOFF_HOURS) - 1)
    return timedelta(hours=DUNNING_BACKOFF_HOURS[index])


def _cancel_retry_jobs(
    db: Session,
    subscription_id: str,
    *,
    reason: str,
    exclude_job_id: str | None = None,
) -> int:
    cancelled = 0
    for job in db.scalars(
        select(Job).where(
            Job.kind == "dunning.retry",
            Job.status == "queued",
        )
    ):
        if exclude_job_id and job.id == exclude_job_id:
            continue
        if (job.payload_json or {}).get("subscription_id") != subscription_id:
            continue
        job.status = "cancelled"
        job.last_error = reason
        cancelled += 1
    return cancelled


def round_half_up_minor(value: int | Decimal) -> int:
    return int(Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def calculate_tax_minor(subtotal_minor: int, rate_bps: int) -> int:
    if subtotal_minor < 0 or rate_bps < 0:
        raise DomainValidationError("Tax subtotal and rate must be non-negative")
    return round_half_up_minor(Decimal(subtotal_minor) * Decimal(rate_bps) / Decimal(10000))


def select_tax_rule(
    db: Session,
    *,
    region: str,
    category: str,
    currency: str,
    as_of: datetime | None = None,
) -> TaxRule:
    moment = as_of or utcnow()
    if isinstance(moment, datetime) and moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    normalized_region = (region or "").strip().upper()
    normalized_currency = (currency or "").strip().upper()
    rules = list(
        db.scalars(
            select(TaxRule)
            .where(
                TaxRule.region == normalized_region,
                TaxRule.category == category,
                TaxRule.currency == normalized_currency,
                TaxRule.status == "active",
            )
            .order_by(TaxRule.effective_from.desc(), TaxRule.version.desc())
        )
    )
    for rule in rules:
        if rule.effective_from <= moment and (
            rule.effective_to is None or rule.effective_to >= moment
        ):
            return rule
    raise DomainValidationError(
        f"没有同时适用于 {normalized_region}/{category}/{normalized_currency} 的有效税务规则，不能套用其他地区规则",
        code="tax_rule_not_found",
        status_code=422,
        details={"region": normalized_region, "category": category, "currency": normalized_currency},
    )


def quote_tax(
    db: Session,
    *,
    region: str,
    category: str,
    subtotal_minor: int,
    currency: str,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    if not isinstance(subtotal_minor, int) or isinstance(subtotal_minor, bool) or subtotal_minor < 0:
        raise DomainValidationError("Tax subtotal_minor must be a non-negative integer")
    rule = select_tax_rule(
        db,
        region=region,
        category=category,
        currency=currency,
        as_of=as_of,
    )
    tax_minor = calculate_tax_minor(subtotal_minor, rule.rate_bps)
    return {
        "applicable": True,
        "region": rule.region,
        "category": rule.category,
        "currency": rule.currency,
        "subtotal_minor": subtotal_minor,
        "tax_minor": tax_minor,
        "total_minor": subtotal_minor + tax_minor,
        "rate_bps": rule.rate_bps,
        "rate_percent": round(rule.rate_bps / 100, 2),
        "rule_id": rule.id,
        "rule_name": rule.name,
        "rule_version": rule.version,
        "rounding_mode": rule.rounding_mode,
        "effective_from": utc_iso(rule.effective_from),
        "effective_to": utc_iso(rule.effective_to) if rule.effective_to else None,
        "calculation": (
            f"round_half_up({subtotal_minor} * {rule.rate_bps} / 10000) = {tax_minor}"
        ),
        "tax_filing_submitted": False,
        "simulated": True,
    }


def tax_rule_dict(rule: TaxRule) -> dict[str, Any]:
    return {
        "id": rule.id,
        "name": rule.name,
        "region": rule.region,
        "category": rule.category,
        "rate_bps": rule.rate_bps,
        "rate_percent": round(rule.rate_bps / 100, 2),
        "currency": rule.currency,
        "effective_from": utc_iso(rule.effective_from),
        "effective_to": utc_iso(rule.effective_to) if rule.effective_to else None,
        "status": rule.status,
        "version": rule.version,
        "rounding_mode": rule.rounding_mode,
        "tax_filing_submitted": False,
        "simulated": True,
    }


def taxes_payload(db: Session) -> dict[str, Any]:
    rules = list(db.scalars(select(TaxRule).order_by(TaxRule.region, TaxRule.category)))
    invoices = list(
        db.scalars(
            select(Invoice)
            .order_by(Invoice.created_at.desc())
            .limit(20)
        )
    )
    lines = [
        {
            "invoice_id": invoice.id,
            "order_id": invoice.order_id,
            "region": (db.get(Customer, invoice.customer_id).region if db.get(Customer, invoice.customer_id) else None),
            "subtotal_minor": invoice.subtotal_minor,
            "tax_minor": invoice.tax_minor,
            "total_minor": invoice.total_minor,
            "currency": invoice.currency,
            "rule_id": invoice.tax_rule_id,
            "rate_bps": invoice.tax_rate_bps,
            "rule_version": invoice.tax_rule_version,
            "rounding_mode": "half_up",
            "snapshot_immutable": True,
            "created_at": utc_iso(invoice.created_at),
        }
        for invoice in invoices
    ]
    return {
        "items": [tax_rule_dict(rule) for rule in rules],
        "rules": [tax_rule_dict(rule) for rule in rules],
        "tax_lines": lines,
        "calculations": lines,
        "supported_regions": sorted({rule.region for rule in rules if rule.status == "active"}),
        "supported_categories": sorted({rule.category for rule in rules if rule.status == "active"}),
        "note": "Tax calculations are deterministic local simulations and are never submitted to a tax authority.",
        "simulated": True,
        "tax_filing_submitted": False,
    }


def subscription_dict(db: Session, subscription: Subscription) -> dict[str, Any]:
    invoices = list(
        db.scalars(
            select(Invoice)
            .where(Invoice.subscription_id == subscription.id)
            .order_by(Invoice.created_at.desc())
        )
    )
    orders = list(
        db.scalars(
            select(Order)
            .where(Order.subscription_id == subscription.id)
            .order_by(Order.created_at.desc())
        )
    )
    payments = list(
        db.scalars(
            select(Payment)
            .where(Payment.subscription_id == subscription.id)
            .order_by(Payment.created_at.desc())
        )
    )
    metadata = subscription.metadata_json or {}
    return {
        "id": subscription.id,
        "customer_id": subscription.customer_id,
        "plan_code": subscription.plan_code,
        "plan_name": subscription.plan_name,
        "status": subscription.status,
        "billing_cycle": subscription.billing_cycle,
        "amount_minor": subscription.amount_minor,
        "currency": subscription.currency,
        "current_period_start": utc_iso(subscription.current_period_start),
        "current_period_end": utc_iso(subscription.current_period_end),
        "next_retry_at": utc_iso(subscription.next_retry_at) if subscription.next_retry_at else None,
        "retry_count": subscription.retry_count,
        "cancel_at_period_end": subscription.cancel_at_period_end,
        "dunning": {
            "active": subscription.status == "past_due" and subscription.next_retry_at is not None,
            "stopped": bool(metadata.get("dunning_stopped", False)),
            "retry_count": subscription.retry_count,
            "next_retry_at": utc_iso(subscription.next_retry_at) if subscription.next_retry_at else None,
            "policy": "backoff_24h_48h_max_3_attempts",
            "backoff_hours": list(DUNNING_BACKOFF_HOURS),
            "max_attempts": DUNNING_MAX_ATTEMPTS,
            "exhausted": bool(metadata.get("dunning_exhausted", False)),
        },
        "metadata": metadata,
        "recent_invoice_ids": [invoice.id for invoice in invoices[:5]],
        "recent_order_ids": [order.id for order in orders[:5]],
        "recent_payment_ids": [payment.id for payment in payments[:5]],
        "created_at": utc_iso(subscription.created_at),
        "updated_at": utc_iso(subscription.updated_at),
    }


def invoice_dict(invoice: Invoice) -> dict[str, Any]:
    return {
        "id": invoice.id,
        "subscription_id": invoice.subscription_id,
        "order_id": invoice.order_id,
        "customer_id": invoice.customer_id,
        "subtotal_minor": invoice.subtotal_minor,
        "tax_minor": invoice.tax_minor,
        "total_minor": invoice.total_minor,
        "currency": invoice.currency,
        "status": invoice.status,
        "tax_rule_id": invoice.tax_rule_id,
        "tax_rate_bps": invoice.tax_rate_bps,
        "tax_rule_version": invoice.tax_rule_version,
        "period_key": invoice.period_key,
        "fx_snapshot": invoice.fx_snapshot,
        "immutable_snapshot": True,
        "created_at": utc_iso(invoice.created_at),
    }


def payment_dict(db: Session, payment: Payment) -> dict[str, Any]:
    from .refunds import refund_dict

    customer = db.get(Customer, payment.customer_id)
    refunds = list(
        db.scalars(
            select(Refund)
            .where(Refund.payment_id == payment.id)
            .order_by(Refund.created_at.asc())
        )
    )
    metadata = payment.metadata_json or {}
    return {
        "id": payment.id,
        "order_id": payment.order_id,
        "invoice_id": payment.invoice_id,
        "subscription_id": payment.subscription_id,
        "customer_id": payment.customer_id,
        "customer_name": customer.name if customer else None,
        "customer_email": customer.email if customer else None,
        "provider": payment.provider,
        "provider_payment_id": payment.provider_payment_id,
        "amount_minor": payment.amount_minor,
        "currency": payment.currency,
        "status": payment.status,
        "captured_at": utc_iso(payment.captured_at) if payment.captured_at else None,
        "failure_code": payment.failure_code,
        "failure_kind": payment.failure_kind,
        "idempotency_key": payment.idempotency_key,
        "refundable_minor": refundable_amount_minor(db, payment),
        "refunded_minor": sum(
            item.amount_minor for item in refunds if item.status == "succeeded"
        ),
        "reserved_minor": sum(
            item.amount_minor
            for item in refunds
            if item.status in {"pending", "processing", "unknown", "succeeded"}
        ),
        "refunds": [refund_dict(db, item) for item in refunds],
        "three_ds": {
            "state": metadata.get("three_ds_state", "not_required"),
            "challenge_id": metadata.get("challenge_id"),
            "deadline": metadata.get("challenge_deadline"),
            "otp_collected": False,
            "pan_collected": False,
        },
        "routed_provider": metadata.get("routed_provider"),
        "execution_adapter": metadata.get("execution_adapter", payment.provider),
        "provider_verified": bool(metadata.get("provider_verified", payment.provider == "local_simulator")),
        "metadata": metadata,
        "created_at": utc_iso(payment.created_at),
        "updated_at": utc_iso(payment.updated_at),
    }


def _add_months(moment: datetime, months: int) -> datetime:
    month = moment.month - 1 + months
    year = moment.year + month // 12
    month = month % 12 + 1
    month_days = [
        31,
        29 if (year % 4 == 0 and year % 100 != 0) or year % 400 == 0 else 28,
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ]
    return moment.replace(year=year, month=month, day=min(moment.day, month_days[month - 1]))


def _next_period_end(start: datetime, cycle: str) -> datetime:
    if cycle == "month":
        return _add_months(start, 1)
    if cycle == "year":
        return _add_months(start, 12)
    return start + timedelta(days=30)


def _payment_operation(
    db: Session,
    payment: Payment,
    *,
    outcome: str,
) -> None:
    simulator = LocalSimulator(secret="local-demo-webhook-secret")
    simulator.create_payment(
        db=db,
        payment_id=payment.id,
        amount_minor=payment.amount_minor,
        currency=payment.currency,
        idempotency_key=payment.idempotency_key,
        outcome=outcome,
        external_id=payment.provider_payment_id,
        source="billing",
    )


def renew_subscription(
    db: Session,
    *,
    subscription_id: str,
    fault_type: str | None = None,
    actor_id: str = "system",
    actor_role: str = "system",
    as_of: datetime | None = None,
) -> dict[str, Any]:
    subscription = db.get(Subscription, subscription_id)
    if not subscription:
        raise DomainNotFoundError(f"订阅不存在：{subscription_id}")
    cycle_end = subscription.current_period_end
    period_start = cycle_end
    period_end = _next_period_end(period_start, subscription.billing_cycle)
    period_key = f"renewal:{subscription.id}:{period_start.date().isoformat()}"
    idempotency_key = f"renew:{subscription.id}:{period_key}"

    with lock_for(f"subscription:{subscription.id}"):
        subscription_meta = dict(subscription.metadata_json or {})
        cancellation = dict(subscription_meta.get("cancellation") or {})
        if subscription.status == "cancelled" or (
            subscription.cancel_at_period_end and not cancellation.get("immediate")
        ):
            applied = bool(cancellation.get("applied_at"))
            if not applied:
                subscription.status = "cancelled"
                cancellation["applied_at"] = utc_iso()
                subscription_meta["cancellation"] = cancellation
                subscription_meta["dunning_stopped"] = True
                subscription_meta["scheduled_change_applied"] = "cancel_at_period_end"
                subscription.metadata_json = subscription_meta
                record_audit(
                    db,
                    trace_id=f"trc_{subscription.id}",
                    action="subscription.cancelled_at_period_end",
                    object_type="subscription",
                    object_id=subscription.id,
                    actor_type="human" if actor_role not in {"agent", "system"} else actor_role,
                    actor_id=actor_id,
                    actor_role=actor_role,
                    payload={
                        "period_key": period_key,
                        "cancel_at_period_end": True,
                        "charged": False,
                    },
                )
            return {
                "subscription": subscription_dict(db, subscription),
                "invoice": None,
                "order": None,
                "payment": None,
                "idempotent_replay": applied,
                "retry_scheduled": False,
                "requires_three_ds": False,
                "cancelled_at_period_end": True,
            }

        existing_payment = db.scalar(
            select(Payment).where(Payment.idempotency_key == idempotency_key)
        )
        if existing_payment:
            invoice = db.get(Invoice, existing_payment.invoice_id) if existing_payment.invoice_id else None
            order = db.get(Order, existing_payment.order_id)
            return {
                "subscription": subscription_dict(db, subscription),
                "invoice": invoice_dict(invoice) if invoice else None,
                "order": order_dict(db, order) if order else None,
                "payment": payment_dict(db, existing_payment),
                "idempotent_replay": True,
                "retry_scheduled": subscription.next_retry_at is not None,
            }

        customer = db.get(Customer, subscription.customer_id)
        if not customer:
            raise DomainNotFoundError("订阅关联客户不存在")
        pending_change = dict(subscription_meta.get("pending_plan_change") or {})
        renewal_amount_minor = int(
            pending_change.get("amount_minor", subscription.amount_minor)
        )
        renewal_plan_name = str(pending_change.get("plan_name") or subscription.plan_name)
        category = {
            "fintech": "saas",
            "ecommerce": "digital_goods",
        }.get(customer.industry, "saas")
        try:
            tax = quote_tax(
                db,
                region=customer.region,
                category="saas" if customer.industry == "fintech" else category,
                subtotal_minor=renewal_amount_minor,
                currency=subscription.currency,
                as_of=as_of or utcnow(),
            )
        except DomainValidationError:
            # A financial services exemption is explicitly defined for US fintech accounts.
            tax = quote_tax(
                db,
                region=customer.region,
                category="financial_services" if customer.industry == "fintech" else "saas",
                subtotal_minor=renewal_amount_minor,
                currency=subscription.currency,
                as_of=as_of or utcnow(),
            )

        suffix = f"renew_{subscription.id}_{period_start.strftime('%Y%m%d')}"
        order = Order(
            id=f"ord_{suffix}",
            customer_id=subscription.customer_id,
            subscription_id=subscription.id,
            description=f"{renewal_plan_name} renewal",
            amount_minor=tax["total_minor"],
            tax_minor=tax["tax_minor"],
            currency=subscription.currency,
            status="pending_payment",
            fulfillment_status="pending",
            fulfillment_count=0,
            metadata_json={
                "renewal_period_key": period_key,
                "renewal_period_start": period_start.isoformat(),
                "renewal_period_end": period_end.isoformat(),
                "tax_quote": tax,
                "source": "subscription_renewal",
                "pending_plan_change": pending_change or None,
            },
        )
        invoice = Invoice(
            id=f"inv_{suffix}",
            subscription_id=subscription.id,
            order_id=order.id,
            customer_id=subscription.customer_id,
            subtotal_minor=renewal_amount_minor,
            tax_minor=tax["tax_minor"],
            total_minor=tax["total_minor"],
            currency=subscription.currency,
            status="open",
            tax_rule_id=tax["rule_id"],
            tax_rate_bps=tax["rate_bps"],
            tax_rule_version=tax["rule_version"],
            period_key=period_key,
            fx_snapshot={
                "original_currency": subscription.currency,
                "settlement_currency": subscription.currency,
                "report_currency": subscription.currency,
                "rate": 1.0,
                "tax_quote": tax,
                "immutable": True,
            },
        )
        fault = (fault_type or "").strip().lower()
        requires_3ds = (
            fault in {"3ds", "3ds_timeout", "requires_action", "renewal_3ds"}
            or (customer.region in {"EU", "FR"} and subscription.currency == "EUR")
        )
        temporary_failure = fault in {
            "temporary_error",
            "renewal_temporary_failure",
            "temporary_decline",
        }
        permanent_failure = fault in {
            "provider_permanent_decline",
            "renewal_permanent_failure",
            "permanent_decline",
        }
        if requires_3ds:
            payment_status = "requires_action"
            channel_outcome = "requires_action"
            failure_code = None
            failure_kind = "needs_action"
        elif temporary_failure:
            payment_status = "failed"
            channel_outcome = "failed"
            failure_code = "temporary_decline"
            failure_kind = "temporary_decline"
        elif permanent_failure:
            payment_status = "failed"
            channel_outcome = "failed"
            failure_code = "permanent_decline"
            failure_kind = "permanent_decline"
        else:
            payment_status = "succeeded"
            channel_outcome = "succeeded"
            failure_code = None
            failure_kind = None
        payment_id = f"pay_{suffix}"
        payment_metadata: dict[str, Any] = {
            "source": "subscription_renewal",
            "renewal_period_key": period_key,
            "execution_adapter": "local_simulator",
            "provider_verified": True,
            "attempt": 1,
        }
        if requires_3ds:
            payment_metadata.update(
                {
                    "three_ds_state": "requires_action",
                    "challenge_id": f"chg_{payment_id}",
                    "challenge_deadline": utc_iso(utcnow() + timedelta(minutes=15)),
                    "authentication_attempts": 0,
                }
            )
            if fault == "3ds_timeout":
                payment_metadata["pending_fault"] = "3ds_timeout"
        payment = Payment(
            id=payment_id,
            order_id=order.id,
            invoice_id=invoice.id,
            subscription_id=subscription.id,
            customer_id=subscription.customer_id,
            provider="local_simulator",
            provider_payment_id=f"sim_{payment_id}",
            amount_minor=tax["total_minor"],
            currency=subscription.currency,
            status=payment_status,
            captured_at=utcnow() if payment_status == "succeeded" else None,
            failure_code=failure_code,
            failure_kind=failure_kind,
            idempotency_key=idempotency_key,
            metadata_json=payment_metadata,
        )
        db.add_all([order, invoice, payment])
        db.flush()
        _payment_operation(db, payment, outcome=channel_outcome)

        retry_scheduled = False
        if payment_status == "succeeded":
            order.status = "paid"
            order.fulfillment_status = "fulfilled"
            order.fulfillment_count = 1
            invoice.status = "paid"
            subscription.status = "active"
            subscription.current_period_start = period_start
            subscription.current_period_end = period_end
            subscription.retry_count = 0
            subscription.next_retry_at = None
            metadata = dict(subscription.metadata_json or {})
            if pending_change:
                subscription.plan_code = str(
                    pending_change.get("plan_code") or subscription.plan_code
                )
                subscription.plan_name = renewal_plan_name
                subscription.amount_minor = renewal_amount_minor
                subscription.billing_cycle = str(
                    pending_change.get("billing_cycle") or subscription.billing_cycle
                )
                metadata.pop("pending_plan_change", None)
                metadata["applied_plan_change"] = {
                    **pending_change,
                    "applied_at": utc_iso(),
                    "period_key": period_key,
                }
            metadata["dunning_stopped"] = True
            metadata["last_renewal_period_key"] = period_key
            subscription.metadata_json = metadata
            post_capture_voucher(
                db,
                payment=payment,
                tax_minor=tax["tax_minor"],
                reference_type="subscription_capture",
                memo=f"Renewal capture {payment.provider_payment_id}",
            )
            persist_outbox(
                db,
                aggregate_type="subscription",
                aggregate_id=subscription.id,
                event_type="subscription.renewed",
                payload={"period_key": period_key, "payment_id": payment.id},
                idempotency_key=f"outbox:renewed:{period_key}",
            )
            simulate_email(
                db,
                case_id=None,
                recipient=customer.email,
                subject=f"Receipt for {renewal_plan_name} renewal",
                body=(
                    f"Your {renewal_plan_name} subscription renewed for "
                    f"{subscription.currency} {tax['total_minor'] / 100:.2f}. "
                    "This message is simulated in the local demo."
                ),
                idempotency_key=f"email:renewed:{period_key}",
            )
        elif requires_3ds:
            subscription.status = "past_due"
            subscription.next_retry_at = None
            simulate_email(
                db,
                case_id=None,
                recipient=customer.email,
                subject="Action required: complete payment authentication",
                body=(
                    "Your renewal requires Strong Customer Authentication. "
                    "Please return to the secure payment page; the local demo never requests an OTP."
                ),
                idempotency_key=f"email:3ds:{period_key}",
            )
        elif temporary_failure:
            retry_scheduled = True
            retry_anchor = _naive_utc(as_of or utcnow())
            subscription.status = "past_due"
            subscription.retry_count = min(DUNNING_MAX_ATTEMPTS, subscription.retry_count + 1)
            subscription.next_retry_at = retry_anchor + _dunning_delay(1)
            retry_job = enqueue_job(
                db,
                kind="dunning.retry",
                payload={
                    "subscription_id": subscription.id,
                    "period_key": period_key,
                    "attempt": 1,
                },
                idempotency_key=f"dunning:{subscription.id}:{period_key}:attempt:2",
            )
            retry_job.run_at = subscription.next_retry_at
            sub_meta = dict(subscription.metadata_json or {})
            sub_meta["dunning_stopped"] = False
            sub_meta["dunning_exhausted"] = False
            sub_meta["dunning_retry_count"] = subscription.retry_count
            sub_meta["next_dunning_attempt"] = 2
            subscription.metadata_json = sub_meta
            simulate_email(
                db,
                case_id=None,
                recipient=customer.email,
                subject="We couldn't process your renewal",
                body=(
                    "A temporary decline occurred. We will retry with 24-hour and "
                    "48-hour backoff, up to three payment attempts in total."
                ),
                idempotency_key=f"email:dunning:{period_key}",
            )
        else:
            subscription.status = "suspended"
            subscription.next_retry_at = None
            metadata = dict(subscription.metadata_json or {})
            metadata["dunning_stopped"] = True
            metadata["permanent_failure_code"] = failure_code
            subscription.metadata_json = metadata
            enqueue_job(
                db,
                kind="dunning.payment_method_update",
                payload={"subscription_id": subscription.id, "period_key": period_key},
                idempotency_key=f"dunning_update:{subscription.id}:{period_key}",
            )
            simulate_email(
                db,
                case_id=None,
                recipient=customer.email,
                subject="Update your payment method",
                body="The renewal was permanently declined. Automatic retries are disabled.",
                idempotency_key=f"email:permanent:{period_key}",
            )
        record_audit(
            db,
            trace_id=f"trc_{invoice.id}",
            action="subscription.renewal_attempt",
            object_type="subscription",
            object_id=subscription.id,
            actor_type="human" if actor_role not in {"agent", "system"} else actor_role,
            actor_id=actor_id,
            actor_role=actor_role,
            payload={
                "period_key": period_key,
                "payment_id": payment.id,
                "payment_status": payment.status,
                "retry_scheduled": retry_scheduled,
                "invoice_id": invoice.id,
            },
        )
        return {
            "subscription": subscription_dict(db, subscription),
            "invoice": invoice_dict(invoice),
            "order": order_dict(db, order),
            "payment": payment_dict(db, payment),
            "idempotent_replay": False,
            "retry_scheduled": retry_scheduled,
            "requires_three_ds": requires_3ds,
        }


def retry_subscription(
    db: Session,
    subscription_id: str,
    *,
    actor_id: str,
    actor_role: str,
    fault_type: str | None = None,
    as_of: datetime | None = None,
    exclude_job_id: str | None = None,
) -> dict[str, Any]:
    subscription = db.get(Subscription, subscription_id)
    if not subscription:
        raise DomainNotFoundError(f"订阅不存在：{subscription_id}")
    normalized_fault = (fault_type or "").strip().lower()
    if normalized_fault and normalized_fault not in DUNNING_TEMPORARY_FAULTS:
        raise DomainValidationError(
            "催收重试只支持模拟临时失败（temporary_decline / temporary_error）",
            code="unsupported_dunning_fault",
            details={"fault_type": normalized_fault},
        )
    if subscription.status not in {"past_due"}:
        raise DomainConflictError("只有 past_due 订阅需要催收重试")
    subscription_meta = dict(subscription.metadata_json or {})
    if subscription_meta.get("dunning_stopped") or subscription.cancel_at_period_end:
        subscription.next_retry_at = None
        _cancel_retry_jobs(db, subscription.id, reason="dunning_stopped")
        raise DomainConflictError(
            "催收已停止或订阅已取消，不能继续重试",
            code="dunning_cancelled",
            details={"dunning_stopped": bool(subscription_meta.get("dunning_stopped")), "cancel_at_period_end": subscription.cancel_at_period_end},
        )
    last_payment = db.scalar(
        select(Payment)
        .where(Payment.subscription_id == subscription.id)
        .order_by(Payment.created_at.desc(), Payment.id.desc())
    )
    if not last_payment:
        raise DomainValidationError("没有可重试的续费账单")
    if last_payment.status == "requires_action":
        raise DomainConflictError("当前支付需要客户完成 3DS，不允许系统代替客户重试")
    if last_payment.failure_kind == "permanent_decline":
        raise DomainConflictError("永久拒付不允许自动重试，请先更新支付方式")
    metadata = last_payment.metadata_json or {}
    period_key = metadata.get("renewal_period_key") or f"renewal:{subscription.id}"
    attempt = int(metadata.get("attempt", 1)) + 1
    current = _naive_utc(as_of or utcnow())
    if attempt > DUNNING_MAX_ATTEMPTS:
        subscription.next_retry_at = None
        subscription.metadata_json = {
            **(subscription.metadata_json or {}),
            "dunning_stopped": True,
            "dunning_exhausted": True,
            "dunning_retry_attempts": DUNNING_MAX_ATTEMPTS,
        }
        _cancel_retry_jobs(db, subscription.id, reason="dunning_exhausted")
        raise DomainConflictError("催收重试已达上限，已进入人工队列", code="dunning_exhausted")
    idem = f"retry:{subscription.id}:{period_key}:{attempt}"
    existing = db.scalar(select(Payment).where(Payment.idempotency_key == idem))
    if existing:
        invoice = db.get(Invoice, existing.invoice_id) if existing.invoice_id else None
        order = db.get(Order, existing.order_id)
        return {
            "subscription": subscription_dict(db, subscription),
            "invoice": invoice_dict(invoice) if invoice else None,
            "order": order_dict(db, order) if order else None,
            "payment": payment_dict(db, existing),
            "idempotent_replay": True,
            "retry_scheduled": existing.status == "failed" and subscription.next_retry_at is not None,
            "next_retry_at": utc_iso(subscription.next_retry_at) if subscription.next_retry_at else None,
            "dunning_exhausted": bool((subscription.metadata_json or {}).get("dunning_exhausted", False)),
        }
    invoice = db.get(Invoice, last_payment.invoice_id) if last_payment.invoice_id else None
    order = db.get(Order, last_payment.order_id)
    if not invoice or not order:
        raise DomainValidationError("续费账单数据不完整")
    is_temporary_failure = normalized_fault in DUNNING_TEMPORARY_FAULTS
    payment_id = f"pay_retry_{subscription.id}_{attempt}"
    payment = Payment(
        id=payment_id,
        order_id=order.id,
        invoice_id=invoice.id,
        subscription_id=subscription.id,
        customer_id=subscription.customer_id,
        provider="local_simulator",
        provider_payment_id=f"sim_{payment_id}",
        amount_minor=invoice.total_minor,
        currency=invoice.currency,
        status="failed" if is_temporary_failure else "succeeded",
        captured_at=None if is_temporary_failure else current,
        failure_code="temporary_decline" if is_temporary_failure else None,
        failure_kind="temporary_decline" if is_temporary_failure else None,
        idempotency_key=idem,
        metadata_json={
            **metadata,
            "attempt": attempt,
            "source": "dunning_retry",
            "execution_adapter": "local_simulator",
            "fault_type": normalized_fault or None,
        },
    )
    db.add(payment)
    db.flush()
    _payment_operation(db, payment, outcome="failed" if is_temporary_failure else "succeeded")
    if is_temporary_failure:
        exhausted = attempt >= DUNNING_MAX_ATTEMPTS
        sub_meta = dict(subscription.metadata_json or {})
        sub_meta["dunning_retry_attempts"] = attempt
        sub_meta["last_dunning_failure_at"] = utc_iso(current)
        subscription.retry_count = min(DUNNING_MAX_ATTEMPTS, attempt)
        if exhausted:
            subscription.next_retry_at = None
            sub_meta["dunning_stopped"] = True
            sub_meta["dunning_exhausted"] = True
            sub_meta["manual_queue_reason"] = "dunning_exhausted"
            sub_meta["next_dunning_attempt"] = None
            subscription.metadata_json = sub_meta
            _cancel_retry_jobs(
                db,
                subscription.id,
                reason="dunning_exhausted",
                exclude_job_id=exclude_job_id,
            )
        else:
            next_attempt = attempt + 1
            next_retry = current + _dunning_delay(attempt)
            subscription.next_retry_at = next_retry
            sub_meta["dunning_stopped"] = False
            sub_meta["dunning_exhausted"] = False
            sub_meta["next_dunning_attempt"] = next_attempt
            subscription.metadata_json = sub_meta
            _cancel_retry_jobs(
                db,
                subscription.id,
                reason=f"superseded_by_attempt_{attempt}",
                exclude_job_id=exclude_job_id,
            )
            next_job = enqueue_job(
                db,
                kind="dunning.retry",
                payload={
                    "subscription_id": subscription.id,
                    "period_key": period_key,
                    "attempt": next_attempt,
                },
                idempotency_key=f"dunning:{subscription.id}:{period_key}:attempt:{next_attempt}",
            )
            next_job.run_at = next_retry
        record_audit(
            db,
            trace_id=f"trc_{payment.id}",
            action="subscription.dunning_retry_failed",
            object_type="subscription",
            object_id=subscription.id,
            actor_type="human" if actor_role not in {"agent", "system"} else actor_role,
            actor_id=actor_id,
            actor_role=actor_role,
            payload={
                "attempt": attempt,
                "payment_id": payment.id,
                "invoice_id": invoice.id,
                "fault_type": normalized_fault,
                "retry_scheduled": not exhausted,
                "next_retry_at": utc_iso(subscription.next_retry_at) if subscription.next_retry_at else None,
                "dunning_exhausted": exhausted,
                "backoff_hours": None if exhausted else int(_dunning_delay(attempt).total_seconds() // 3600),
            },
        )
        return {
            "subscription": subscription_dict(db, subscription),
            "invoice": invoice_dict(invoice),
            "order": order_dict(db, order),
            "payment": payment_dict(db, payment),
            "idempotent_replay": False,
            "retry_scheduled": not exhausted,
            "next_retry_at": utc_iso(subscription.next_retry_at) if subscription.next_retry_at else None,
            "dunning_exhausted": exhausted,
        }
    order.status = "paid"
    order.fulfillment_status = "fulfilled"
    order.fulfillment_count += 1
    invoice.status = "paid"
    renewal_start = order.metadata_json.get("renewal_period_start")
    renewal_end = order.metadata_json.get("renewal_period_end")
    if renewal_start:
        subscription.current_period_start = datetime.fromisoformat(renewal_start)
    if renewal_end:
        subscription.current_period_end = datetime.fromisoformat(renewal_end)
    subscription.status = "active"
    subscription.retry_count = 0
    subscription.next_retry_at = None
    subscription.metadata_json = {
        **(subscription.metadata_json or {}),
        "dunning_stopped": True,
        "dunning_exhausted": False,
        "last_renewal_period_key": period_key,
        "next_dunning_attempt": None,
    }
    pending_change = dict((subscription.metadata_json or {}).get("pending_plan_change") or {})
    order_pending = dict((order.metadata_json or {}).get("pending_plan_change") or {})
    applied_change = pending_change or order_pending
    if applied_change:
        subscription.plan_code = str(
            applied_change.get("plan_code") or subscription.plan_code
        )
        subscription.plan_name = str(
            applied_change.get("plan_name") or subscription.plan_name
        )
        subscription.amount_minor = int(
            applied_change.get("amount_minor", subscription.amount_minor)
        )
        subscription.billing_cycle = str(
            applied_change.get("billing_cycle") or subscription.billing_cycle
        )
        subscription_meta = dict(subscription.metadata_json or {})
        subscription_meta.pop("pending_plan_change", None)
        subscription_meta["applied_plan_change"] = {
            **applied_change,
            "applied_at": utc_iso(),
            "period_key": period_key,
        }
        subscription.metadata_json = subscription_meta
    post_capture_voucher(
        db,
        payment=payment,
        tax_minor=invoice.tax_minor,
        reference_type="subscription_capture",
        memo=f"Successful dunning retry attempt {attempt}",
    )
    _cancel_retry_jobs(
        db,
        subscription.id,
        reason="subscription_recovered",
        exclude_job_id=exclude_job_id,
    )
    record_audit(
        db,
        trace_id=f"trc_{payment.id}",
        action="subscription.dunning_retry_succeeded",
        object_type="subscription",
        object_id=subscription.id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={"attempt": attempt, "payment_id": payment.id, "invoice_id": invoice.id},
    )
    return {
        "subscription": subscription_dict(db, subscription),
        "invoice": invoice_dict(invoice),
        "order": order_dict(db, order),
        "payment": payment_dict(db, payment),
        "idempotent_replay": False,
        "retry_scheduled": False,
        "next_retry_at": None,
        "dunning_exhausted": False,
    }


def change_subscription_plan(
    db: Session,
    *,
    subscription_id: str,
    plan_code: str,
    effective: str = "immediate",
    amount_minor: int | None = None,
    plan_name: str | None = None,
    billing_cycle: str | None = None,
    actor_id: str = "system",
    actor_role: str = "system",
) -> dict[str, Any]:
    subscription = db.get(Subscription, subscription_id)
    if not subscription:
        raise DomainNotFoundError(f"订阅不存在：{subscription_id}")
    plan = PLAN_CATALOG.get(plan_code, {})
    target_amount = amount_minor if amount_minor is not None else plan.get("amount_minor")
    target_name = plan_name or plan.get("plan_name") or plan_code.replace("_", " ").title()
    target_cycle = billing_cycle or plan.get("billing_cycle") or subscription.billing_cycle
    if not isinstance(target_amount, int) or target_amount <= 0:
        raise DomainValidationError("未知套餐，且未提供有效的 amount_minor")
    if effective not in {"immediate", "period_end"}:
        raise DomainValidationError("effective 只能是 immediate 或 period_end")
    if effective == "period_end":
        metadata = dict(subscription.metadata_json or {})
        metadata["pending_plan_change"] = {
            "plan_code": plan_code,
            "plan_name": target_name,
            "amount_minor": target_amount,
            "billing_cycle": target_cycle,
            "effective_at": utc_iso(subscription.current_period_end),
            "requested_by": actor_id,
        }
        subscription.metadata_json = metadata
        record_audit(
            db,
            trace_id=f"trc_{subscription.id}",
            action="subscription.plan_change_scheduled",
            object_type="subscription",
            object_id=subscription.id,
            actor_type="human",
            actor_id=actor_id,
            actor_role=actor_role,
            payload=metadata["pending_plan_change"],
        )
        return {
            "subscription": subscription_dict(db, subscription),
            "invoice": None,
            "payment": None,
            "proration": None,
            "scheduled": True,
        }

    now = utcnow()
    period_start = subscription.current_period_start
    period_end = subscription.current_period_end
    total_seconds = max(1, int((period_end - period_start).total_seconds()))
    remaining_seconds = max(0, min(total_seconds, int((period_end - now).total_seconds())))
    remaining_ratio = Decimal(remaining_seconds) / Decimal(total_seconds)
    old_credit = round_half_up_minor(Decimal(subscription.amount_minor) * remaining_ratio)
    new_charge = round_half_up_minor(Decimal(target_amount) * remaining_ratio)
    net_minor = new_charge - old_credit
    change_direction = (
        "upgrade" if target_amount > subscription.amount_minor else
        "downgrade" if target_amount < subscription.amount_minor else "same_price"
    )
    change_key = f"{subscription.id}:{int(now.timestamp())}:{plan_code}"
    invoice_id = "inv_proration_" + hashlib.sha256(change_key.encode()).hexdigest()[:12]
    order_id = "ord_proration_" + hashlib.sha256(change_key.encode()).hexdigest()[:12]
    proration = {
        "effective_at": utc_iso(now),
        "period_start": utc_iso(period_start),
        "period_end": utc_iso(period_end),
        "remaining_seconds": remaining_seconds,
        "total_seconds": total_seconds,
        "remaining_ratio": str(remaining_ratio.quantize(Decimal("0.000001"))),
        "old_amount_minor": subscription.amount_minor,
        "new_amount_minor": target_amount,
        "credited_old_minor": old_credit,
        "charged_new_minor": new_charge,
        "net_minor": net_minor,
        "direction": change_direction,
        "formula": "round_half_up(amount * remaining_seconds / total_seconds)",
    }
    if net_minor > 0:
        customer = db.get(Customer, subscription.customer_id)
        tax = quote_tax(
            db,
            region=customer.region,
            category="saas",
            subtotal_minor=net_minor,
            currency=subscription.currency,
            as_of=now,
        ) if customer else {
            "tax_minor": 0,
            "total_minor": net_minor,
            "rule_id": None,
            "rate_bps": 0,
            "rule_version": "v1",
        }
        total_minor = net_minor + int(tax.get("tax_minor", 0))
        tax_minor = int(tax.get("tax_minor", 0))
        invoice_status = "paid"
        order_status = "paid"
        fulfillment_status = "fulfilled"
    else:
        tax = {"tax_minor": 0, "total_minor": net_minor, "rule_id": None, "rate_bps": 0, "rule_version": "v1"}
        total_minor = net_minor
        tax_minor = 0
        invoice_status = "credit_note"
        order_status = "credited"
        fulfillment_status = "not_applicable"
    invoice = Invoice(
        id=invoice_id,
        subscription_id=subscription.id,
        order_id=order_id,
        customer_id=subscription.customer_id,
        subtotal_minor=net_minor,
        tax_minor=tax_minor,
        total_minor=total_minor,
        currency=subscription.currency,
        status=invoice_status,
        tax_rule_id=tax.get("rule_id"),
        tax_rate_bps=int(tax.get("rate_bps", 0)),
        tax_rule_version=str(tax.get("rule_version", "v1")),
        period_key=f"proration:{change_key}",
        fx_snapshot={
            "original_currency": subscription.currency,
            "settlement_currency": subscription.currency,
            "rate": 1.0,
            "proration": proration,
            "immutable": True,
        },
    )
    order = Order(
        id=order_id,
        customer_id=subscription.customer_id,
        subscription_id=subscription.id,
        description=f"Plan change {subscription.plan_code} → {plan_code} ({change_direction})",
        amount_minor=total_minor,
        tax_minor=tax_minor,
        currency=subscription.currency,
        status=order_status,
        fulfillment_status=fulfillment_status,
        fulfillment_count=1 if net_minor > 0 else 0,
        metadata_json={
            "change_type": "proration",
            "proration": proration,
            "old_plan_code": subscription.plan_code,
            "new_plan_code": plan_code,
            "new_plan_name": target_name,
            "historical_invoice_modified": False,
        },
    )
    db.add_all([invoice, order])
    db.flush()
    payment = None
    if net_minor > 0:
        payment_id = "pay_proration_" + hashlib.sha256(change_key.encode()).hexdigest()[:12]
        payment = Payment(
            id=payment_id,
            order_id=order.id,
            invoice_id=invoice.id,
            subscription_id=subscription.id,
            customer_id=subscription.customer_id,
            provider="local_simulator",
            provider_payment_id=f"sim_{payment_id}",
            amount_minor=total_minor,
            currency=subscription.currency,
            status="succeeded",
            captured_at=now,
            idempotency_key=f"proration:{change_key}",
            metadata_json={
                "source": "plan_change_proration",
                "execution_adapter": "local_simulator",
                "provider_verified": True,
                "proration": proration,
            },
        )
        db.add(payment)
        db.flush()
        _payment_operation(db, payment, outcome="succeeded")
        post_capture_voucher(
            db,
            payment=payment,
            tax_minor=tax_minor,
            reference_type="subscription_capture",
            memo="Proration charge on plan change",
        )
    elif net_minor < 0:
        add_voucher(
            db,
            entries=[
                {
                    "account": "subscription_revenue",
                    "side": "debit",
                    "amount_minor": abs(net_minor),
                    "currency": subscription.currency,
                },
                {
                    "account": "customer_credit_liability",
                    "side": "credit",
                    "amount_minor": abs(net_minor),
                    "currency": subscription.currency,
                },
            ],
            entry_type="proration_credit",
            reference_type="invoice",
            reference_id=invoice.id,
            currency=subscription.currency,
            memo="Immediate downgrade proration credit",
            idempotency_key=f"proration_credit:{invoice.id}",
            prefix="vprc",
        )
    subscription.plan_code = plan_code
    subscription.plan_name = target_name
    subscription.amount_minor = target_amount
    subscription.billing_cycle = target_cycle
    metadata = dict(subscription.metadata_json or {})
    metadata.pop("pending_plan_change", None)
    metadata["last_plan_change"] = proration
    subscription.metadata_json = metadata
    record_audit(
        db,
        trace_id=f"trc_{invoice.id}",
        action="subscription.plan_changed",
        object_type="subscription",
        object_id=subscription.id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={
            "old_plan_code": order.metadata_json.get("old_plan_code"),
            "new_plan_code": plan_code,
            "proration": proration,
            "invoice_id": invoice.id,
            "payment_id": payment.id if payment else None,
        },
    )
    return {
        "subscription": subscription_dict(db, subscription),
        "invoice": invoice_dict(invoice),
        "order": order_dict(db, order),
        "payment": payment_dict(db, payment) if payment else None,
        "proration": proration,
        "scheduled": False,
    }


def cancel_subscription(
    db: Session,
    *,
    subscription_id: str,
    immediate: bool = False,
    reason: str = "",
    actor_id: str = "system",
    actor_role: str = "system",
) -> dict[str, Any]:
    subscription = db.get(Subscription, subscription_id)
    if not subscription:
        raise DomainNotFoundError(f"订阅不存在：{subscription_id}")
    metadata = dict(subscription.metadata_json or {})
    metadata["cancellation"] = {
        "immediate": immediate,
        "reason": reason.strip(),
        "requested_by": actor_id,
        "requested_at": utc_iso(),
    }
    metadata["dunning_stopped"] = True
    metadata["dunning_exhausted"] = False
    subscription.next_retry_at = None
    subscription.cancel_at_period_end = True
    cancelled_jobs = _cancel_retry_jobs(
        db,
        subscription.id,
        reason="subscription_cancelled",
    )
    metadata["cancelled_dunning_jobs"] = cancelled_jobs
    metadata["dunning_cancelled_at"] = utc_iso()
    if immediate:
        subscription.status = "cancelled"
        subscription.current_period_end = utcnow()
    subscription.metadata_json = metadata
    record_audit(
        db,
        trace_id=f"trc_{subscription.id}",
        action="subscription.cancelled_immediately" if immediate else "subscription.cancel_scheduled",
        object_type="subscription",
        object_id=subscription.id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={**metadata["cancellation"], "cancelled_dunning_jobs": cancelled_jobs},
    )
    return {
        "subscription": subscription_dict(db, subscription),
        "immediate": immediate,
        "cancelled_dunning_jobs": cancelled_jobs,
    }


def complete_3ds_authentication(
    db: Session,
    *,
    payment_id: str,
    outcome: str,
    event_id: str | None = None,
    actor_id: str = "customer-simulator",
    actor_role: str = "customer",
) -> dict[str, Any]:
    payment = db.get(Payment, payment_id)
    if not payment:
        raise DomainNotFoundError(f"支付单不存在：{payment_id}")
    normalized = (outcome or "").strip().lower()
    if normalized not in {"success", "failed", "abandoned", "timeout"}:
        raise DomainValidationError("3DS outcome 只能是 success、failed、abandoned 或 timeout")
    terminal_payment = {"succeeded", "failed", "abandoned"}
    meta = dict(payment.metadata_json or {})
    if payment.status in terminal_payment:
        final_state = meta.get("three_ds_state", payment.status)
        requested = "abandoned" if normalized == "timeout" else normalized
        if final_state == requested or payment.status == requested:
            return {
                "payment": payment_dict(db, payment),
                "idempotent_replay": True,
                "ledger_posted": payment.status == "succeeded",
            }
        raise DomainConflictError(
            f"支付已处于终态 {payment.status}，不能改为 {requested}",
            details={"current_status": payment.status, "requested": requested},
        )
    if payment.status not in {"requires_action", "challenge"}:
        raise DomainConflictError(
            f"当前支付状态 {payment.status} 不处于 3DS 认证流程",
            details={"current_status": payment.status},
        )
    meta["three_ds_state"] = "challenge"
    meta["authentication_attempts"] = int(meta.get("authentication_attempts", 0)) + 1
    meta["challenge_event_id"] = event_id or f"evt_3ds_{new_id('evt', 8)}"
    meta["pan_collected"] = False
    meta["otp_collected"] = False
    payment.status = "challenge"
    payment.metadata_json = meta
    db.flush()

    final = "abandoned" if normalized == "timeout" else normalized
    meta = dict(payment.metadata_json or {})
    meta["three_ds_state"] = final
    meta["three_ds_completed_at"] = utc_iso()
    ledger_posted = False
    if final == "success":
        payment.status = "succeeded"
        payment.captured_at = utcnow()
        payment.failure_code = None
        payment.failure_kind = None
        meta["three_ds_state"] = "success"
        payment.metadata_json = meta
        invoice = db.get(Invoice, payment.invoice_id) if payment.invoice_id else None
        order = db.get(Order, payment.order_id)
        subscription = (
            db.get(Subscription, payment.subscription_id)
            if payment.subscription_id
            else None
        )
        tax_minor = invoice.tax_minor if invoice else 0
        if invoice:
            invoice.status = "paid"
        if order:
            order.status = "paid"
            order.fulfillment_status = "fulfilled"
            order.fulfillment_count += 1
        if subscription:
            subscription.status = "active"
            subscription.retry_count = 0
            subscription.next_retry_at = None
            renewal_start = (order.metadata_json or {}).get("renewal_period_start") if order else None
            renewal_end = (order.metadata_json or {}).get("renewal_period_end") if order else None
            if renewal_start:
                subscription.current_period_start = datetime.fromisoformat(renewal_start)
            if renewal_end:
                subscription.current_period_end = datetime.fromisoformat(renewal_end)
            sub_meta = dict(subscription.metadata_json or {})
            sub_meta["dunning_stopped"] = True
            subscription.metadata_json = sub_meta
        simulator = LocalSimulator(secret="local-demo-webhook-secret")
        try:
            simulator.set_operation_status(db, external_id=payment.provider_payment_id, status="succeeded")
        except ProviderError:
            pass
        _, _, created = post_capture_voucher(
            db,
            payment=payment,
            tax_minor=tax_minor,
            reference_type="subscription_capture",
            memo="3DS authentication succeeded; capture permitted",
        )
        ledger_posted = created
    else:
        payment.status = "failed" if final == "failed" else "abandoned"
        payment.captured_at = None
        payment.failure_kind = "3ds_failed" if final == "failed" else "3ds_timeout"
        payment.failure_code = (
            "challenge_failed"
            if final == "failed"
            else ("3ds_timeout" if normalized == "timeout" else "challenge_abandoned")
        )
        meta["failure_reason"] = payment.failure_code
        payment.metadata_json = meta
        order = db.get(Order, payment.order_id)
        if order:
            order.status = "payment_failed"
            order.fulfillment_status = "pending"
        invoice = db.get(Invoice, payment.invoice_id) if payment.invoice_id else None
        if invoice:
            invoice.status = "open"
        subscription = (
            db.get(Subscription, payment.subscription_id)
            if payment.subscription_id
            else None
        )
        if subscription:
            subscription.status = "past_due"
            subscription.next_retry_at = None
            sub_meta = dict(subscription.metadata_json or {})
            sub_meta["three_ds_failure"] = payment.failure_code
            sub_meta["payment_method_update_required"] = True
            subscription.metadata_json = sub_meta
        simulator = LocalSimulator(secret="local-demo-webhook-secret")
        try:
            simulator.set_operation_status(db, external_id=payment.provider_payment_id, status="failed")
        except ProviderError:
            pass
        customer = db.get(Customer, payment.customer_id) if payment.customer_id else None
        if customer:
            simulate_email(
                db,
                case_id=None,
                recipient=customer.email,
                subject="Payment authentication was not completed",
                body=(
                    "We did not capture your payment. Please use the secure link to update your "
                    "payment method or retry later. This is a simulated customer email."
                ),
                idempotency_key=f"email:3ds:failed:{payment.id}",
            )
    record_trace(
        db,
        trace_id=f"trc_{payment.id}",
        agent_name="payment-authenticator",
        tool_name="payment.apply_3ds_result",
        status="ok" if final == "success" else "failed",
        input_summary={"payment_id": payment.id, "outcome": normalized, "event_id": meta.get("challenge_event_id")},
        output_summary={
            "payment_status": payment.status,
            "captured": payment.status == "succeeded",
            "ledger_posted": ledger_posted,
        },
        duration_ms=18,
    )
    record_audit(
        db,
        trace_id=f"trc_{payment.id}",
        action="payment.3ds_completed",
        object_type="payment",
        object_id=payment.id,
        actor_type="human" if actor_role not in {"system", "customer"} else actor_role,
        actor_id=actor_id,
        actor_role=actor_role,
        payload={
            "outcome": normalized,
            "final_state": final,
            "captured": payment.status == "succeeded",
            "ledger_posted": ledger_posted,
            "event_id": meta.get("challenge_event_id"),
        },
    )
    return {
        "payment": payment_dict(db, payment),
        "idempotent_replay": False,
        "ledger_posted": ledger_posted,
    }


def order_dict(db: Session, order: Order) -> dict[str, Any]:
    payment_ids = [
        payment.id
        for payment in db.scalars(
            select(Payment).where(Payment.order_id == order.id).order_by(Payment.created_at.asc())
        )
    ]
    return {
        "id": order.id,
        "customer_id": order.customer_id,
        "subscription_id": order.subscription_id,
        "description": order.description,
        "amount_minor": order.amount_minor,
        "tax_minor": order.tax_minor,
        "currency": order.currency,
        "status": order.status,
        "fulfillment_status": order.fulfillment_status,
        "fulfillment_count": order.fulfillment_count,
        "payment_ids": payment_ids,
        "metadata": order.metadata_json,
        "created_at": utc_iso(order.created_at),
        "updated_at": utc_iso(order.updated_at),
    }
