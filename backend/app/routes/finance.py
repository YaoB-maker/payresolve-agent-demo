from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Header, Query, UploadFile
from sqlalchemy import select

from ..config import get_settings
from ..domain.billing import (
    cancel_subscription,
    change_subscription_plan,
    complete_3ds_authentication,
    invoice_dict,
    order_dict,
    payment_dict,
    quote_tax,
    renew_subscription,
    retry_subscription,
    subscription_dict,
    taxes_payload,
)
from ..domain.disputes import (
    apply_dispute_outcome,
    dispute_dict,
    disputes_payload,
    draft_dispute_evidence,
    submit_dispute,
)
from ..domain.errors import DomainConflictError, DomainForbiddenError, DomainNotFoundError, DomainValidationError
from ..domain.ledger import ledger_entry_dict, trial_balance
from ..domain.orchestration import (
    compute_route,
    orchestration_payload,
    providers_payload,
    set_provider_health,
    settlement_dict,
)
from ..domain.reconciliation import (
    import_settlement_batches,
    issue_dict,
    parse_settlement_csv,
    rematch_issue,
    resolve_reconciliation_issue,
    run_dict,
    run_reconciliation,
)
from ..domain.refunds import create_refund, query_refund_outcome, refund_dict, submit_refund
from ..models import (
    Customer,
    Dispute,
    Invoice,
    LedgerEntry,
    Order,
    Payment,
    ReconciliationIssue,
    ReconciliationRun,
    Refund,
    SettlementBatch,
    Subscription,
)
from ..schemas import (
    CancelSubscriptionRequest,
    ChangePlanRequest,
    DisputeDraftRequest,
    DisputeOutcomeRequest,
    DisputeSubmitRequest,
    OrchestrationRouteRequest,
    ProviderHealthRequest,
    ReconciliationRematchRequest,
    ReconciliationResolveRequest,
    RefundCreateRequest,
    SettlementBatchImportItem,
    SettlementImportRequest,
    SubscriptionRenewRequest,
    SubscriptionRetryRequest,
    ThreeDSRequest,
    TaxQuoteRequest,
)
from ..services.audit import lock_for, utc_iso
from .deps import (
    AuthUser,
    DbSession,
    FinanceActor,
    OperationsActor,
    ReleaseActor,
    RiskActor,
)


router = APIRouter(prefix="/api", tags=["finance"])


def _list_payload(key: str, items: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {"items": items, key: items, "total": len(items), **extra}


def _customer_summary(customer: Customer | None) -> dict[str, Any] | None:
    if not customer:
        return None
    return {
        "id": customer.id,
        "name": customer.name,
        "email": customer.email,
        "region": customer.region,
        "locale": customer.locale,
        "currency": customer.currency,
        "card_last4": customer.card_last4,
        "industry": customer.industry,
        "risk_profile": customer.risk_profile,
        "tokenized_payment_method": True,
    }


def _subscription_view(db: DbSession, subscription: Subscription) -> dict[str, Any]:
    item = subscription_dict(db, subscription)
    customer = db.get(Customer, subscription.customer_id)
    metadata = subscription.metadata_json or {}
    item.update(
        {
            "customer": _customer_summary(customer),
            "customer_name": customer.name if customer else None,
            "customer_email": customer.email if customer else None,
            "entitlement": metadata.get("entitlement", subscription.plan_name),
            "entitlement_status": (
                "active"
                if subscription.status == "active"
                else "suspended"
                if subscription.status in {"suspended", "cancelled"}
                else "pending"
            ),
            "dunning_status": (
                "retry_scheduled"
                if subscription.status == "past_due" and subscription.next_retry_at
                else "payment_method_update_required"
                if subscription.status == "past_due"
                else "stopped"
            ),
            "next_billing_at": item["current_period_end"],
        }
    )
    return item


def _issue_counts(issues: list[ReconciliationIssue]) -> dict[str, int]:
    return {
        state: sum(1 for issue in issues if issue.status == state)
        for state in sorted({issue.status for issue in issues})
    }


def _payments_payload(
    db: DbSession,
    *,
    payment_status: str | None = None,
    customer_id: str | None = None,
    provider: str | None = None,
    currency: str | None = None,
) -> list[dict[str, Any]]:
    query = select(Payment).order_by(Payment.created_at.desc())
    if payment_status:
        query = query.where(Payment.status == payment_status.strip().lower())
    if customer_id:
        query = query.where(Payment.customer_id == customer_id)
    if provider:
        query = query.where(Payment.provider == provider.strip().lower())
    if currency:
        query = query.where(Payment.currency == currency.strip().upper())
    return [payment_dict(db, payment) for payment in db.scalars(query)]


@router.get("/payments")
def get_payments(
    _user: AuthUser,
    db: DbSession,
    status: str | None = Query(default=None),
    customer_id: str | None = Query(default=None),
    provider: str | None = Query(default=None),
    currency: str | None = Query(default=None),
) -> dict[str, Any]:
    items = _payments_payload(
        db,
        payment_status=status,
        customer_id=customer_id,
        provider=provider,
        currency=currency,
    )
    refunds = [
        refund_dict(db, refund)
        for refund in db.scalars(select(Refund).order_by(Refund.created_at.desc()))
    ]
    return _list_payload("payments", items, refunds=refunds, refund_count=len(refunds))


@router.get("/payments/{payment_id}")
def get_payment(payment_id: str, _user: AuthUser, db: DbSession) -> dict[str, Any]:
    payment = db.get(Payment, payment_id)
    if not payment:
        raise DomainNotFoundError(f"支付单不存在：{payment_id}")
    detail = payment_dict(db, payment)
    order = db.get(Order, payment.order_id)
    invoice = db.get(Invoice, payment.invoice_id) if payment.invoice_id else None
    customer = db.get(Customer, payment.customer_id)
    return {
        "payment": detail,
        "item": detail,
        "order": order_dict(db, order) if order else None,
        "invoice": invoice_dict(invoice) if invoice else None,
        "customer": _customer_summary(customer),
    }


@router.post("/payments/{payment_id}/refund")
def post_payment_refund(
    payment_id: str,
    payload: RefundCreateRequest,
    user: FinanceActor,
    db: DbSession,
    idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    if (payload.fault_type or "").strip():
        raise DomainForbiddenError(
            "退款故障只能由发布管理员在案例故障演练中注入",
            code="fault_injection_requires_release_drill",
        )
    body_key = (payload.idempotency_key or "").strip()
    header_key = (idempotency_header or "").strip()
    if body_key and header_key and body_key != header_key:
        raise DomainValidationError("请求体与 Idempotency-Key 请求头中的幂等键不一致")
    idempotency_key = body_key or header_key
    if not idempotency_key:
        raise DomainValidationError(
            "退款写操作必须提供唯一幂等键",
            code="idempotency_key_required",
        )

    payment = db.get(Payment, payment_id)
    if not payment:
        raise DomainNotFoundError(f"支付单不存在：{payment_id}")
    customer = db.get(Customer, payment.customer_id)
    risk_level = str(((customer.risk_profile or {}) if customer else {}).get("level", "unknown")).lower()
    threshold = get_settings().auto_refund_threshold_minor
    if payload.amount_minor > threshold or risk_level != "low":
        raise DomainConflictError(
            "该退款超过自动处理阈值或命中风险异常，必须通过案例生成方案并完成人工审批",
            code="manual_approval_required",
            details={
                "amount_minor": payload.amount_minor,
                "threshold_minor": threshold,
                "risk_level": risk_level,
            },
        )

    refund, replay = create_refund(
        db,
        payment_id=payment_id,
        amount_minor=payload.amount_minor,
        currency=payload.currency,
        reason=payload.reason,
        idempotency_key=idempotency_key,
        fee_minor=payload.fee_minor,
        fee_bearer=payload.fee_bearer,
        case_id=payload.case_id,
        actor_id=user.id,
        actor_role=user.role,
    )
    result = submit_refund(
        db,
        refund,
        trace_id=(refund.metadata_json or {}).get("trace_id"),
        case_id=payload.case_id,
        actor_id=user.id,
        actor_role=user.role,
    )
    refund = result["refund"]
    db.commit()
    return {
        "ok": result["status"] == "succeeded",
        "refund": refund_dict(db, refund),
        "payment": payment_dict(db, payment),
        "status": result["status"],
        "needs_query": bool(result.get("needs_query")),
        "idempotent_replay": bool(replay or result.get("idempotent_replay")),
        "external_status": result.get("external_status"),
        "ledger_voucher_id": (refund.metadata_json or {}).get("ledger_voucher_id"),
    }


@router.post("/payments/{payment_id}/3ds")
def post_payment_3ds(
    payment_id: str,
    payload: ThreeDSRequest,
    user: FinanceActor,
    db: DbSession,
) -> dict[str, Any]:
    with lock_for(f"payment:{payment_id}"):
        result = complete_3ds_authentication(
            db,
            payment_id=payment_id,
            outcome=payload.outcome,
            event_id=payload.event_id,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return {"ok": True, **result}


@router.get("/refunds")
def get_refunds(
    _user: AuthUser,
    db: DbSession,
    payment_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    query = select(Refund).order_by(Refund.created_at.desc())
    if payment_id:
        query = query.where(Refund.payment_id == payment_id)
    if status:
        query = query.where(Refund.status == status.strip().lower())
    items = [refund_dict(db, refund) for refund in db.scalars(query)]
    return _list_payload("refunds", items)


@router.get("/refunds/{refund_id}")
def get_refund(refund_id: str, _user: AuthUser, db: DbSession) -> dict[str, Any]:
    refund = db.get(Refund, refund_id)
    if not refund:
        raise DomainNotFoundError(f"退款单不存在：{refund_id}")
    return {"refund": refund_dict(db, refund), "item": refund_dict(db, refund)}


@router.post("/refunds/{refund_id}/query")
def post_refund_query(refund_id: str, user: FinanceActor, db: DbSession) -> dict[str, Any]:
    with lock_for(f"refund:{refund_id}"):
        refund = db.get(Refund, refund_id)
        if not refund:
            raise DomainNotFoundError(f"退款单不存在：{refund_id}")
        result = query_refund_outcome(
            db,
            refund,
            trace_id=(refund.metadata_json or {}).get("trace_id"),
            case_id=(refund.metadata_json or {}).get("case_id"),
            actor_id=user.id,
            actor_role=user.role,
        )
        refund = result["refund"]
        db.commit()
        return {
            "ok": result["status"] == "succeeded",
            "refund": refund_dict(db, refund),
            "status": result["status"],
            "needs_query": bool(result.get("needs_query")),
            "external_status": result.get("external_status"),
        }


@router.get("/subscriptions")
def get_subscriptions(
    _user: AuthUser,
    db: DbSession,
    status: str | None = Query(default=None),
    customer_id: str | None = Query(default=None),
) -> dict[str, Any]:
    query = select(Subscription).order_by(Subscription.created_at.desc())
    if status:
        query = query.where(Subscription.status == status.strip().lower())
    if customer_id:
        query = query.where(Subscription.customer_id == customer_id)
    items = [_subscription_view(db, subscription) for subscription in db.scalars(query)]
    return _list_payload("subscriptions", items)


@router.get("/subscriptions/{subscription_id}")
def get_subscription(subscription_id: str, _user: AuthUser, db: DbSession) -> dict[str, Any]:
    subscription = db.get(Subscription, subscription_id)
    if not subscription:
        raise DomainNotFoundError(f"订阅不存在：{subscription_id}")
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
    detail = _subscription_view(db, subscription)
    return {
        "subscription": detail,
        "invoices": [invoice_dict(item) for item in invoices],
        "orders": [order_dict(db, item) for item in orders],
        "payments": [payment_dict(db, item) for item in payments],
    }


@router.post("/subscriptions/{subscription_id}/renew")
def post_subscription_renew(
    subscription_id: str,
    user: FinanceActor,
    db: DbSession,
    payload: SubscriptionRenewRequest | None = None,
) -> dict[str, Any]:
    with lock_for(f"subscription:{subscription_id}"):
        result = renew_subscription(
            db,
            subscription_id=subscription_id,
            fault_type=payload.fault_type if payload else None,
            as_of=payload.as_of if payload else None,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        subscription = db.get(Subscription, subscription_id)
        return {
            "ok": True,
            **result,
            "subscription": _subscription_view(db, subscription) if subscription else result["subscription"],
        }


@router.post("/subscriptions/{subscription_id}/retry")
def post_subscription_retry(
    subscription_id: str,
    user: FinanceActor,
    db: DbSession,
    payload: SubscriptionRetryRequest | None = None,
) -> dict[str, Any]:
    with lock_for(f"subscription:{subscription_id}"):
        result = retry_subscription(
            db,
            subscription_id,
            fault_type=payload.fault_type if payload else None,
            as_of=payload.as_of if payload else None,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        subscription = db.get(Subscription, subscription_id)
        return {
            "ok": True,
            **result,
            "subscription": _subscription_view(db, subscription) if subscription else result["subscription"],
        }


@router.post("/subscriptions/{subscription_id}/change-plan")
def post_subscription_change_plan(
    subscription_id: str,
    payload: ChangePlanRequest,
    user: FinanceActor,
    db: DbSession,
) -> dict[str, Any]:
    with lock_for(f"subscription:{subscription_id}"):
        result = change_subscription_plan(
            db,
            subscription_id=subscription_id,
            plan_code=payload.plan_code,
            effective=payload.effective,
            amount_minor=payload.amount_minor,
            plan_name=payload.plan_name,
            billing_cycle=payload.billing_cycle,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        subscription = db.get(Subscription, subscription_id)
        return {
            "ok": True,
            **result,
            "subscription": _subscription_view(db, subscription) if subscription else result["subscription"],
        }


@router.post("/subscriptions/{subscription_id}/upgrade")
def post_subscription_upgrade(
    subscription_id: str,
    payload: ChangePlanRequest,
    user: FinanceActor,
    db: DbSession,
) -> dict[str, Any]:
    return post_subscription_change_plan(subscription_id, payload, user, db)


@router.post("/subscriptions/{subscription_id}/downgrade")
def post_subscription_downgrade(
    subscription_id: str,
    payload: ChangePlanRequest,
    user: FinanceActor,
    db: DbSession,
) -> dict[str, Any]:
    return post_subscription_change_plan(subscription_id, payload, user, db)


@router.post("/subscriptions/{subscription_id}/cancel")
def post_subscription_cancel(
    subscription_id: str,
    user: FinanceActor,
    db: DbSession,
    payload: CancelSubscriptionRequest | None = None,
) -> dict[str, Any]:
    with lock_for(f"subscription:{subscription_id}"):
        result = cancel_subscription(
            db,
            subscription_id=subscription_id,
            immediate=payload.immediate if payload else False,
            reason=payload.reason if payload else "",
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        subscription = db.get(Subscription, subscription_id)
        return {
            "ok": True,
            **result,
            "subscription": _subscription_view(db, subscription) if subscription else result["subscription"],
        }


@router.get("/orders")
def get_orders(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    orders = list(db.scalars(select(Order).order_by(Order.created_at.desc())))
    return _list_payload("orders", [order_dict(db, item) for item in orders])


@router.get("/orders/{order_id}")
def get_order(order_id: str, _user: AuthUser, db: DbSession) -> dict[str, Any]:
    order = db.get(Order, order_id)
    if not order:
        raise DomainNotFoundError(f"订单不存在：{order_id}")
    detail = order_dict(db, order)
    invoice = db.scalar(
        select(Invoice).where(Invoice.order_id == order.id).order_by(Invoice.created_at.desc())
    )
    payments = list(
        db.scalars(
            select(Payment).where(Payment.order_id == order.id).order_by(Payment.created_at.asc())
        )
    )
    return {
        "order": detail,
        "invoice": invoice_dict(invoice) if invoice else None,
        "payments": [payment_dict(db, item) for item in payments],
    }


@router.get("/invoices")
def get_invoices(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    invoices = list(db.scalars(select(Invoice).order_by(Invoice.created_at.desc())))
    return _list_payload("invoices", [invoice_dict(item) for item in invoices])


@router.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: str, _user: AuthUser, db: DbSession) -> dict[str, Any]:
    invoice = db.get(Invoice, invoice_id)
    if not invoice:
        raise DomainNotFoundError(f"账单不存在：{invoice_id}")
    return {"invoice": invoice_dict(invoice), "item": invoice_dict(invoice)}


@router.get("/customers")
def get_customers(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    customers = list(db.scalars(select(Customer).order_by(Customer.created_at.asc())))
    return _list_payload("customers", [_customer_summary(customer) for customer in customers])


@router.get("/customers/{customer_id}")
def get_customer(customer_id: str, _user: AuthUser, db: DbSession) -> dict[str, Any]:
    customer = db.get(Customer, customer_id)
    if not customer:
        raise DomainNotFoundError(f"客户不存在：{customer_id}")
    return {"customer": _customer_summary(customer)}


@router.get("/ledger")
def get_ledger(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    entries = list(
        db.scalars(select(LedgerEntry).order_by(LedgerEntry.created_at.asc(), LedgerEntry.id.asc()))
    )
    balance = trial_balance(db)
    entry_items: list[dict[str, Any]] = []
    for entry in entries:
        item = ledger_entry_dict(entry)
        item["debit_minor"] = entry.amount_minor if entry.side == "debit" else 0
        item["credit_minor"] = entry.amount_minor if entry.side == "credit" else 0
        entry_items.append(item)
    accounts = []
    for key, values in sorted(balance["accounts"].items()):
        currency, account = key.split(":", 1)
        accounts.append(
            {
                "id": key,
                "account": account,
                "currency": currency,
                "debit_minor": values["debit"],
                "credit_minor": values["credit"],
                "balance_minor": values["balance"],
            }
        )
    settlements = [
        settlement_dict(batch)
        for batch in db.scalars(select(SettlementBatch).order_by(SettlementBatch.created_at.desc()))
    ]
    summary = {
        "balanced": balance["balanced"],
        "status": balance["status"],
        "entry_count": balance["entry_count"],
        "voucher_count": balance["voucher_count"],
        "currencies": balance["currencies"],
    }
    return {
        "items": entry_items,
        "entries": entry_items,
        "accounts": accounts,
        "settlements": settlements,
        "settlement_batches": settlements,
        "summary": summary,
        **summary,
        "immutable": True,
        "append_only": True,
    }


@router.get("/taxes")
def get_taxes(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    payload = taxes_payload(db)
    lines = payload["tax_lines"]
    payload["summary"] = {
        "tax_line_count": len(lines),
        "tax_total_minor": sum(int(item.get("tax_minor", 0)) for item in lines),
        "invoice_count": len({item.get("invoice_id") for item in lines if item.get("invoice_id")}),
        "currency": "MULTI",
    }
    return payload


@router.post("/taxes/quote")
def post_tax_quote(payload: TaxQuoteRequest, _user: AuthUser, db: DbSession) -> dict[str, Any]:
    return quote_tax(
        db,
        region=payload.region,
        category=payload.category,
        subtotal_minor=payload.subtotal_minor,
        currency=payload.currency,
        as_of=payload.as_of,
    )


@router.get("/providers")
def get_providers(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    payload = providers_payload(db)
    payload["checked_at"] = utc_iso()
    return payload


@router.get("/providers/{provider_id}")
def get_provider(provider_id: str, _user: AuthUser, db: DbSession) -> dict[str, Any]:
    payload = providers_payload(db)
    normalized = provider_id.strip().lower().replace(".", "_").replace("-", "_")
    for item in payload["items"]:
        if item["id"] == normalized or item["key"] == normalized:
            return {"provider": item, "item": item}
    raise DomainNotFoundError(f"支付渠道不存在：{provider_id}")


@router.post("/providers/{provider_id}/health")
def post_provider_health(
    provider_id: str,
    payload: ProviderHealthRequest,
    user: ReleaseActor,
    db: DbSession,
) -> dict[str, Any]:
    with lock_for(f"provider:health:{provider_id}"):
        result = set_provider_health(
            db,
            provider_id=provider_id,
            status=payload.status,
            reason=payload.reason,
            error_rate=payload.error_rate,
            latency_ms=payload.latency_ms,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return {"ok": True, "health": result, **result}


@router.get("/orchestration")
def get_orchestration(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    return orchestration_payload(db)


@router.post("/orchestration/route")
def post_orchestration_route(
    payload: OrchestrationRouteRequest,
    user: OperationsActor,
    db: DbSession,
) -> dict[str, Any]:
    with lock_for(f"orchestration:{payload.order_id or 'preview'}"):
        result = compute_route(
            db,
            region=payload.region,
            currency=payload.currency,
            risk_level=payload.risk_level,
            amount_minor=payload.amount_minor,
            order_id=payload.order_id,
            persist=bool(payload.order_id),
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return {"ok": True, "route": result, **result}


@router.get("/settlements")
def get_settlements(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    payload = orchestration_payload(db)
    items = payload["settlements"]
    return _list_payload("settlements", items, settlement_batches=items)


@router.post("/settlements/import")
def post_settlements_import(
    payload: SettlementBatchImportItem | SettlementImportRequest | list[SettlementBatchImportItem],
    user: FinanceActor,
    db: DbSession,
) -> dict[str, Any]:
    if isinstance(payload, list):
        records = [item.model_dump(exclude_none=True) for item in payload]
        source = "api_json_list"
    elif isinstance(payload, SettlementImportRequest):
        records = [item.model_dump(exclude_none=True) for item in payload.batches]
        source = payload.source or "api_json"
    else:
        records = [payload.model_dump(exclude_none=True)]
        source = payload.source or "api_json"
    with lock_for("settlement:import"):
        result = import_settlement_batches(
            db,
            records,
            actor_id=user.id,
            actor_role=user.role,
            source=source,
        )
        db.commit()
        return result


@router.post("/settlements/import/csv")
async def post_settlements_import_csv(
    user: FinanceActor,
    db: DbSession,
    file: UploadFile = File(...),
) -> dict[str, Any]:
    raw = await file.read()
    records = parse_settlement_csv(raw)
    source = f"csv:{file.filename or 'settlements.csv'}"
    with lock_for("settlement:import"):
        result = import_settlement_batches(
            db,
            records,
            actor_id=user.id,
            actor_role=user.role,
            source=source,
        )
        db.commit()
        return result


@router.get("/acquiring")
def get_acquiring(_user: AuthUser, db: DbSession) -> dict[str, Any]:
    payload = orchestration_payload(db)
    items = payload["acquiring_records"]
    return _list_payload("acquiring_records", items, acquiring=items)


@router.get("/reconciliation/runs")
def get_reconciliation_runs(
    _user: AuthUser,
    db: DbSession,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    runs = list(
        db.scalars(
            select(ReconciliationRun)
            .order_by(ReconciliationRun.created_at.desc())
            .limit(limit)
        )
    )
    items = [run_dict(run) for run in runs]
    return _list_payload("runs", items, latest_run=items[0] if items else None)


@router.get("/reconciliation/issues")
def get_reconciliation_issues(
    _user: AuthUser,
    db: DbSession,
    status: str | None = Query(default=None),
    issue_type: str | None = Query(default=None),
    run_id: str | None = Query(default=None),
) -> dict[str, Any]:
    query = select(ReconciliationIssue).order_by(ReconciliationIssue.created_at.desc())
    if status:
        query = query.where(ReconciliationIssue.status == status.strip().lower())
    else:
        query = query.where(ReconciliationIssue.status != "superseded")
    if issue_type:
        query = query.where(ReconciliationIssue.issue_type == issue_type.strip().lower())
    if run_id:
        query = query.where(ReconciliationIssue.run_id == run_id)
    issues = list(db.scalars(query))
    all_issues = list(
        db.scalars(
            select(ReconciliationIssue).where(
                ReconciliationIssue.status != "superseded"
            )
        )
    )
    runs = list(
        db.scalars(
            select(ReconciliationRun)
            .order_by(ReconciliationRun.created_at.desc())
            .limit(20)
        )
    )
    latest = db.get(ReconciliationRun, run_id) if run_id else (runs[0] if runs else None)
    latest_dict = run_dict(latest) if latest else None
    summary = (
        {
            **latest_dict["summary"],
            "id": latest_dict["id"],
            "status": latest_dict["status"],
            "matched_count": latest_dict["matched_count"],
            "issue_count": latest_dict["issue_count"],
            "match_rate": latest_dict["match_rate"],
            "imported_count": latest_dict["imported_count"],
            "created_at": latest_dict["created_at"],
        }
        if latest_dict
        else {}
    )
    return {
        "items": [issue_dict(issue) for issue in issues],
        "issues": [issue_dict(issue) for issue in issues],
        "runs": [run_dict(run) for run in runs],
        "latest_run": latest_dict,
        "summary": summary,
        "counts": _issue_counts(all_issues),
        "open_count": sum(1 for issue in all_issues if issue.status == "open"),
        "tolerance_minor": 0,
        "ledger_mutation_policy": "manual_confirmation_required",
    }


@router.get("/reconciliation/issues/{issue_id}")
def get_reconciliation_issue(issue_id: str, _user: AuthUser, db: DbSession) -> dict[str, Any]:
    issue = db.get(ReconciliationIssue, issue_id)
    if not issue:
        raise DomainNotFoundError(f"对账差异单不存在：{issue_id}")
    return {"issue": issue_dict(issue), "item": issue_dict(issue)}


@router.post("/reconciliation/run")
def post_reconciliation_run(user: RiskActor, db: DbSession) -> dict[str, Any]:
    with lock_for("reconciliation:run"):
        run = run_reconciliation(
            db,
            trigger="manual",
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        detail = run_dict(run)
        return {"ok": True, "run": detail, "latest_run": detail, **detail}


@router.post("/reconciliation/issues/{issue_id}/resolve")
def post_reconciliation_resolve(
    issue_id: str,
    payload: ReconciliationResolveRequest,
    user: RiskActor,
    db: DbSession,
) -> dict[str, Any]:
    with lock_for(f"reconciliation:issue:{issue_id}"):
        issue = resolve_reconciliation_issue(
            db,
            issue_id=issue_id,
            note=payload.note,
            action=payload.action,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        detail = issue_dict(issue)
        return {"ok": True, "issue": detail, "item": detail, "ledger_mutated_directly": False}


@router.post("/reconciliation/issues/{issue_id}/rematch")
def post_reconciliation_rematch(
    issue_id: str,
    user: RiskActor,
    db: DbSession,
    payload: ReconciliationRematchRequest | None = None,
) -> dict[str, Any]:
    with lock_for(f"reconciliation:issue:{issue_id}"):
        run = rematch_issue(
            db,
            issue_id=issue_id,
            note=payload.note if payload else "triggered_rematch",
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        issue = db.get(ReconciliationIssue, issue_id)
        return {
            "ok": True,
            "run": run_dict(run),
            "issue": issue_dict(issue) if issue else None,
        }


@router.get("/disputes")
def get_disputes(
    _user: AuthUser,
    db: DbSession,
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    payload = disputes_payload(db, status=status)
    payload["disputes"] = payload["items"]
    payload["total"] = len(payload["items"])
    return payload


@router.get("/disputes/{dispute_id}")
def get_dispute(dispute_id: str, _user: AuthUser, db: DbSession) -> dict[str, Any]:
    dispute = db.get(Dispute, dispute_id)
    if not dispute:
        raise DomainNotFoundError(f"拒付单不存在：{dispute_id}")
    detail = dispute_dict(db, dispute)
    return {"dispute": detail, "item": detail}


@router.post("/disputes/{dispute_id}/draft")
def post_dispute_draft(
    dispute_id: str,
    user: FinanceActor,
    db: DbSession,
    payload: DisputeDraftRequest | None = None,
) -> dict[str, Any]:
    with lock_for(f"dispute:{dispute_id}"):
        dispute = draft_dispute_evidence(
            db,
            dispute_id=dispute_id,
            tone=payload.tone if payload else "formal",
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        detail = dispute_dict(db, dispute)
        return {
            "ok": True,
            "dispute": detail,
            "draft": dispute.evidence_draft,
            "requires_human_review": True,
            "real_submission": False,
        }


@router.post("/disputes/{dispute_id}/submit")
def post_dispute_submit(
    dispute_id: str,
    user: FinanceActor,
    db: DbSession,
    payload: DisputeSubmitRequest | None = None,
) -> dict[str, Any]:
    with lock_for(f"dispute:{dispute_id}"):
        dispute = submit_dispute(
            db,
            dispute_id=dispute_id,
            note=payload.note if payload else "",
            reviewed=payload.reviewed if payload else None,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        detail = dispute_dict(db, dispute)
        return {
            "ok": True,
            "dispute": detail,
            "simulation_only": True,
            "real_submission": False,
        }


@router.post("/disputes/{dispute_id}/outcome")
def post_dispute_outcome(
    dispute_id: str,
    payload: DisputeOutcomeRequest,
    user: RiskActor,
    db: DbSession,
) -> dict[str, Any]:
    with lock_for(f"dispute:{dispute_id}"):
        dispute, voucher_id = apply_dispute_outcome(
            db,
            dispute_id=dispute_id,
            outcome=payload.outcome,
            note=payload.note,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        detail = dispute_dict(db, dispute)
        return {
            "ok": True,
            "dispute": detail,
            "voucher_id": voucher_id,
            "simulation_only": True,
            "real_card_network": False,
        }
