from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    AcquiringRecord,
    OrchestrationRecord,
    Payment,
    ProviderHealth,
    SettlementBatch,
    utcnow,
)
from ..providers import provider_catalog
from ..services.audit import new_id, record_audit, utc_iso
from .errors import DomainNotFoundError, DomainValidationError


HIGH_RISK_PREFERENCE = {
    "stripe": 0.14,
    "adyen": 0.08,
    "checkout_com": 0.05,
}
HEALTH_PENALTY = {
    "healthy": 0.05,
    "unverified": 0.0,
    "degraded": 0.45,
    "unavailable": 10.0,
}


def health_overrides(db: Session) -> dict[str, dict[str, Any]]:
    rows = list(db.scalars(select(ProviderHealth)))
    return {
        row.provider_id: {
            "status": row.status,
            "error_rate": row.error_rate,
            "latency_ms": row.latency_ms,
            "reason": row.reason,
            "updated_at": utc_iso(row.updated_at),
        }
        for row in rows
    }


def providers_payload(db: Session) -> dict[str, Any]:
    catalog = provider_catalog()
    overrides = health_overrides(db)
    items: list[dict[str, Any]] = []
    for item in catalog:
        row = dict(item)
        override = overrides.get(row["id"])
        effective_health = override["status"] if override else (
            "healthy" if row["verified"] else "unverified"
        )
        row["channel_health"] = effective_health
        row["health_state"] = effective_health
        row["health_override"] = override
        row["runtime_health"] = {
            "status": effective_health,
            "error_rate": override["error_rate"] if override else 0.0,
            "latency_ms": override["latency_ms"] if override else (18 if row["verified"] else 0),
            "reason": override["reason"] if override else row["validation_status"],
            "updated_at": override["updated_at"] if override else None,
        }
        items.append(row)
    return {
        "items": items,
        "providers": items,
        "total": len(items),
        "verified_count": sum(1 for item in items if item["verified"]),
        "unverified_count": sum(1 for item in items if not item["verified"]),
        "local_execution_adapter": "local_simulator",
        "external_dispatch_enabled": False,
        "real_sandbox_verified": False,
        "capability_matrix": {
            item["id"]: {
                "regions": item["regions"],
                "currencies": item["currencies"],
                "three_ds": item["three_ds"],
                "refund_supported": item["refund_supported"],
                "subscriptions_supported": item["subscriptions_supported"],
                "disputes_supported": item["disputes_supported"],
                "settlement_supported": item["settlement_supported"],
                "pricing": item["pricing"],
                "verified": item["verified"],
                "channel_health": item["channel_health"],
            }
            for item in items
        },
    }


def set_provider_health(
    db: Session,
    *,
    provider_id: str,
    status: str,
    reason: str,
    error_rate: float = 0.0,
    latency_ms: int = 0,
    actor_id: str,
    actor_role: str,
) -> dict[str, Any]:
    catalog_ids = {item["id"] for item in provider_catalog()}
    if provider_id not in catalog_ids:
        raise DomainNotFoundError(f"支付渠道不存在：{provider_id}")
    normalized = status.strip().lower()
    if normalized not in {"healthy", "degraded", "unavailable", "unverified"}:
        raise DomainValidationError("渠道健康状态只能是 healthy、degraded、unavailable 或 unverified")
    row = db.get(ProviderHealth, provider_id)
    if not row:
        row = ProviderHealth(provider_id=provider_id)
        db.add(row)
    row.status = normalized
    row.reason = reason.strip() or "manual local health drill"
    row.error_rate = max(0.0, min(1.0, float(error_rate)))
    row.latency_ms = max(0, int(latency_ms))
    record_audit(
        db,
        trace_id=f"trc_health_{provider_id}",
        action="provider.health_changed",
        object_type="provider",
        object_id=provider_id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={
            "status": normalized,
            "reason": row.reason,
            "error_rate": row.error_rate,
            "latency_ms": row.latency_ms,
        },
    )
    return {
        "provider_id": provider_id,
        "status": normalized,
        "error_rate": row.error_rate,
        "latency_ms": row.latency_ms,
        "reason": row.reason,
        "updated_at": utc_iso(row.updated_at),
        "external_dispatch_enabled": False,
    }


def rank_providers(
    db: Session,
    *,
    region: str,
    currency: str,
    risk_level: str = "low",
    amount_minor: int = 0,
    exclude_providers: set[str] | None = None,
) -> list[dict[str, Any]]:
    normalized_region = (region or "").strip().upper()
    normalized_currency = (currency or "").strip().upper()
    normalized_risk = (risk_level or "low").strip().lower()
    excluded = exclude_providers or set()
    overrides = health_overrides(db)
    candidates: list[dict[str, Any]] = []
    for provider in provider_catalog():
        if provider["kind"] == "local_simulator" or provider["id"] in excluded:
            continue
        regions = provider.get("regions", [])
        currencies = provider.get("currencies", [])
        if "*" not in regions and normalized_region not in regions:
            continue
        if "*" not in currencies and normalized_currency not in currencies:
            continue
        pricing = provider.get("pricing", {})
        percent_bps = int(pricing.get("percent_bps", 300))
        fixed_minor = int(pricing.get("fixed_minor_usd", 30))
        cost_score = max(0.0, (450 - percent_bps - min(fixed_minor, 50)) / 450)
        health = overrides.get(provider["id"], {}).get("status") or "unverified"
        penalty = HEALTH_PENALTY.get(health, 0.15)
        capability_score = 0.35 + 0.20 + 0.20
        risk_bonus = HIGH_RISK_PREFERENCE.get(provider["id"], 0.0) if normalized_risk == "high" else 0.0
        health_bonus = HEALTH_PENALTY.get(health, 0.0) if health in {"healthy", "unverified"} else -penalty
        score = capability_score + cost_score * 0.15 + risk_bonus + health_bonus
        if health == "unavailable":
            score = -1.0
        matched_reasons = [
            f"region={normalized_region}",
            f"currency={normalized_currency}",
            f"fee={percent_bps}bps+{fixed_minor}",
            f"health={health}",
        ]
        if normalized_risk == "high" and risk_bonus:
            matched_reasons.append("high_risk_preference")
        candidates.append(
            {
                "provider": provider["id"],
                "name": provider["name"],
                "score": round(score, 6),
                "verified": False,
                "simulated": True,
                "capability_match": True,
                "cost_score": round(cost_score, 6),
                "risk_bonus": risk_bonus,
                "health": health,
                "available": health != "unavailable",
                "reason": "; ".join(matched_reasons),
                "settlement_currencies": provider.get("settlement_currencies", []),
                "pricing": pricing,
            }
        )
    candidates.sort(
        key=lambda item: (
            item["available"],
            item["score"],
            float(item["score"]),
            item["provider"],
        ),
        reverse=True,
    )
    return candidates


def _unknown_payment_for_order(db: Session, order_id: str) -> Payment | None:
    return db.scalar(
        select(Payment)
        .where(Payment.order_id == order_id, Payment.status == "unknown")
        .order_by(Payment.created_at.desc())
    )


def compute_route(
    db: Session,
    *,
    region: str,
    currency: str,
    risk_level: str = "low",
    amount_minor: int = 0,
    order_id: str | None = None,
    persist: bool = False,
    actor_id: str = "agent",
    actor_role: str = "agent",
) -> dict[str, Any]:
    if order_id:
        unknown = _unknown_payment_for_order(db, order_id)
        if unknown:
            from .errors import DomainConflictError

            raise DomainConflictError(
                "原支付结果未知，禁止切换渠道或重新路由，必须先查询原渠道",
                code="unknown_outcome_blocks_failover",
                details={
                    "payment_id": unknown.id,
                    "provider": unknown.provider,
                    "status": "unknown",
                },
            )
    candidates = rank_providers(
        db,
        region=region,
        currency=currency,
        risk_level=risk_level,
        amount_minor=amount_minor,
    )
    available = [item for item in candidates if item["available"]]
    selected = available[0]["provider"] if available else "local_simulator"
    reason = (
        f"Selected {selected} by capability, cost, risk and health scores; "
        "external channel is a simulated route only and local execution uses Local Simulator."
        if available
        else "No verified external capability; fallback to Local Simulator."
    )
    result = {
        "selected_provider": selected,
        "routing_mode": "simulated_route",
        "execution_adapter": "local_simulator",
        "real_sandbox_verified": False,
        "candidates": candidates,
        "region": region.upper(),
        "currency": currency.upper(),
        "risk_level": risk_level.lower(),
        "amount_minor": amount_minor,
        "reason": reason,
        "unknown_outcome_policy": "query_original_provider_before_any_failover",
    }
    if persist and order_id:
        overrides = health_overrides(db)
        record = OrchestrationRecord(
            id=new_id("orch", 12),
            order_id=order_id,
            region=region.upper(),
            currency=currency.upper(),
            risk_level=risk_level.lower(),
            selected_provider=selected,
            candidates_json=candidates,
            capability_snapshot={
                "region": region.upper(),
                "currency": currency.upper(),
                "real_sandbox_verified": False,
                "execution_adapter": "local_simulator",
            },
            health_snapshot={
                provider["id"]: overrides.get(provider["id"], {}).get("status")
                or ("healthy" if provider["verified"] else "unverified")
                for provider in provider_catalog()
            },
            reason=reason,
            status="simulated_route",
        )
        db.add(record)
        db.flush()
        record_audit(
            db,
            trace_id=f"trc_{record.id}",
            action="orchestration.route_created",
            object_type="orchestration_record",
            object_id=record.id,
            actor_type="human" if actor_role not in {"agent", "system"} else actor_role,
            actor_id=actor_id,
            actor_role=actor_role,
            payload={
                "order_id": order_id,
                "selected_provider": selected,
                "simulated_route": True,
                "unknown_outcome_policy": result["unknown_outcome_policy"],
            },
        )
        result["record_id"] = record.id
    return result


def orchestration_record_dict(record: OrchestrationRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "order_id": record.order_id,
        "region": record.region,
        "currency": record.currency,
        "risk_level": record.risk_level,
        "selected_provider": record.selected_provider,
        "candidates": record.candidates_json,
        "capability_snapshot": record.capability_snapshot,
        "health_snapshot": record.health_snapshot,
        "reason": record.reason,
        "status": record.status,
        "execution_adapter": "local_simulator",
        "real_sandbox_verified": False,
        "simulated": True,
        "created_at": utc_iso(record.created_at),
        "updated_at": utc_iso(record.updated_at),
    }


def acquiring_record_dict(record: AcquiringRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "provider": record.provider,
        "merchant_account": record.merchant_account,
        "region": record.region,
        "card_scheme": record.card_scheme,
        "supported_currencies": record.supported_currency_json,
        "currency": record.currency,
        "acquiring_reference": record.acquiring_reference,
        "status": record.status,
        "real_provider_verified": False,
        "created_at": utc_iso(record.created_at),
    }


def settlement_dict(batch: SettlementBatch) -> dict[str, Any]:
    metadata = batch.metadata_json or {}
    return {
        "id": batch.id,
        "provider": batch.provider,
        "original_currency": batch.original_currency,
        "gross_original_minor": batch.gross_original_minor,
        "settlement_currency": batch.settlement_currency,
        "report_currency": metadata.get("report_currency", batch.settlement_currency),
        "acquiring_id": metadata.get("acquiring_id"),
        "payment_id": metadata.get("payment_id"),
        "payment_ids": metadata.get("payment_ids", []),
        "source": metadata.get("source"),
        "imported": bool(metadata.get("imported", False)),
        "gross_minor": batch.gross_minor,
        "fee_minor": batch.fee_minor,
        "net_minor": batch.net_minor,
        "actual_net_minor": batch.actual_net_minor,
        "reported_fee_minor": metadata.get("reported_fee_minor", batch.fee_minor),
        "reported_net_minor": metadata.get("reported_net_minor", batch.actual_net_minor),
        "fx_rate": batch.fx_rate,
        "fx_rate_source": batch.fx_rate_source,
        "fx_effective_at": utc_iso(batch.fx_effective_at),
        "fx_rounding": batch.fx_rounding,
        "fx_direction": metadata.get("fx_direction", "same_currency"),
        "calculation": metadata.get("calculation"),
        "status": batch.status,
        "reference": batch.reference,
        "metadata": metadata,
        "created_at": utc_iso(batch.created_at),
    }


def orchestration_payload(db: Session) -> dict[str, Any]:
    records = list(
        db.scalars(
            select(OrchestrationRecord).order_by(OrchestrationRecord.created_at.desc())
        )
    )
    acquisitions = list(
        db.scalars(select(AcquiringRecord).order_by(AcquiringRecord.created_at.desc()))
    )
    settlements = list(
        db.scalars(select(SettlementBatch).order_by(SettlementBatch.created_at.desc()))
    )
    providers = providers_payload(db)
    return {
        "records": [orchestration_record_dict(record) for record in records],
        "routes": [orchestration_record_dict(record) for record in records],
        "acquiring_records": [acquiring_record_dict(item) for item in acquisitions],
        "acquiring": [acquiring_record_dict(item) for item in acquisitions],
        "settlement_batches": [settlement_dict(item) for item in settlements],
        "settlements": [settlement_dict(item) for item in settlements],
        "providers": providers["items"],
        "routing_rules": {
            "version": "routing-v1.0",
            "factors": [
                "region",
                "currency",
                "provider_capability",
                "risk_level",
                "cost",
                "health",
            ],
            "unknown_outcome_policy": "query_original_provider_before_failover",
            "unknown_outcome_failover_allowed": False,
            "real_dispatch_enabled": False,
        },
        "settlement_policy": {
            "currencies_separated": True,
            "snapshot_preserved": True,
            "rounding_mode": "half_up",
            "double_conversion_forbidden": True,
        },
        "simulation_only": True,
    }
