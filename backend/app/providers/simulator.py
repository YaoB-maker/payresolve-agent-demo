from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .base import ConfigValidation, ProviderAdapter, ProviderError, ProviderResult
from ..models import ProviderOperation


class LocalSimulator(ProviderAdapter):
    provider_id = "local_simulator"
    display_name = "Local Simulator"
    kind = "local_simulator"
    required_config = ("webhook_secret",)
    capabilities_matrix = {
        "regions": ["*"],
        "currencies": ["USD", "EUR", "GBP", "AUD", "HKD", "SGD", "CNY", "JPY"],
        "card_schemes": ["visa", "mastercard", "amex"],
        "refund_supported": True,
        "partial_refund": True,
        "query_supported": True,
        "webhook_supported": True,
        "subscriptions_supported": True,
        "disputes_supported": True,
        "settlement_supported": True,
        "three_ds": True,
        "zero_downtime_failover": True,
        "settlement_currencies": ["USD", "EUR", "GBP", "AUD", "HKD", "SGD", "CNY"],
        "pricing": {
            "percent_bps": 250,
            "fixed_minor_usd": 20,
            "settlement_fee_bps": 80,
        },
        "sandbox": "local_deterministic_simulator",
    }

    def __init__(self, config: dict[str, Any] | None = None, *, secret: str = "") -> None:
        super().__init__(config)
        self.secret = secret or str(self.config.get("webhook_secret", "")) or "local-demo-webhook-secret"

    def validate_config(self) -> ConfigValidation:
        return ConfigValidation(
            valid=True,
            provider=self.provider_id,
            configured=True,
            validation_status="verified_local_simulator",
            sandbox_status="local_simulator",
            message="Deterministic local simulator; no external traffic and no real funds.",
        )

    def _persist(
        self,
        db: Session | None,
        *,
        operation_type: str,
        external_id: str,
        idempotency_key: str,
        status: str,
        amount_minor: int,
        currency: str,
        payload: dict[str, Any],
    ) -> ProviderResult:
        if db is not None:
            existing = db.scalar(
                select(ProviderOperation).where(
                    ProviderOperation.provider == self.provider_id,
                    ProviderOperation.idempotency_key == idempotency_key,
                )
            )
            if existing:
                return ProviderResult(
                    external_id=existing.external_id,
                    status=existing.status,
                    raw={
                        "provider": self.provider_id,
                        "simulated": True,
                        "idempotent_replay": True,
                        **existing.payload_json,
                    },
                )
            operation = ProviderOperation(
                id=f"pop_{uuid.uuid4().hex[:14]}",
                provider=self.provider_id,
                operation_type=operation_type,
                external_id=external_id,
                idempotency_key=idempotency_key,
                status=status,
                amount_minor=amount_minor,
                currency=currency,
                payload_json=payload,
            )
            db.add(operation)
        return ProviderResult(
            external_id=external_id,
            status=status,
            raw={"provider": self.provider_id, "simulated": True, **payload},
        )

    def create_payment(
        self,
        *,
        db: Session | None = None,
        payment_id: str,
        amount_minor: int,
        currency: str,
        idempotency_key: str,
        outcome: str = "succeeded",
        **kwargs: Any,
    ) -> ProviderResult:
        external_id = kwargs.pop("external_id", None) or f"sim_pay_{payment_id}"
        normalized = {
            "succeeded": "succeeded",
            "captured": "succeeded",
            "requires_action": "requires_action",
            "failed": "failed",
        }.get(outcome, outcome)
        return self._persist(
            db,
            operation_type="payment",
            external_id=external_id,
            idempotency_key=idempotency_key,
            status=normalized,
            amount_minor=amount_minor,
            currency=currency,
            payload={
                "payment_id": payment_id,
                "amount_minor": amount_minor,
                "currency": currency,
                **kwargs,
            },
        )

    def capture_payment(self, external_id: str, **kwargs: Any) -> ProviderResult:
        return ProviderResult(
            external_id=external_id,
            status="succeeded",
            raw={"provider": self.provider_id, "simulated": True, "captured": True},
        )

    def create_refund(
        self,
        *,
        db: Session | None = None,
        payment_id: str,
        amount_minor: int,
        currency: str,
        idempotency_key: str,
        outcome: str = "succeeded",
        **kwargs: Any,
    ) -> ProviderResult:
        digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:16]
        external_id = kwargs.pop("external_id", None) or f"re_sim_{digest}"
        status = {
            "accept": "succeeded",
            "accepted": "succeeded",
            "succeeded": "succeeded",
            "processing": "processing",
            "failed": "failed",
            "declined": "failed",
        }.get(outcome, outcome)
        if status not in {"succeeded", "processing", "failed"}:
            raise ProviderError(
                kind="invalid_request",
                code="invalid_simulator_outcome",
                message=f"Unsupported local simulator outcome: {outcome}",
            )
        return self._persist(
            db,
            operation_type="refund",
            external_id=external_id,
            idempotency_key=idempotency_key,
            status=status,
            amount_minor=amount_minor,
            currency=currency,
            payload={
                "payment_id": payment_id,
                "amount_minor": amount_minor,
                "currency": currency,
                **kwargs,
            },
        )

    def set_operation_status(
        self,
        db: Session,
        *,
        external_id: str,
        status: str,
    ) -> ProviderResult:
        operation = db.scalar(
            select(ProviderOperation).where(
                ProviderOperation.provider == self.provider_id,
                ProviderOperation.external_id == external_id,
            )
        )
        if not operation:
            raise ProviderError(
                kind="invalid_request",
                code="operation_not_found",
                message=f"Unknown simulator operation {external_id}",
            )
        operation.status = status
        return ProviderResult(
            external_id=operation.external_id,
            status=operation.status,
            raw={"provider": self.provider_id, "simulated": True, **operation.payload_json},
        )

    def query_refund(
        self,
        external_id: str,
        *,
        db: Session | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        if db is None:
            raise ProviderError(
                kind="configuration_error",
                code="simulator_store_missing",
                message="Local simulator query requires its persisted operation store.",
            )
        operation = db.scalar(
            select(ProviderOperation).where(
                ProviderOperation.provider == self.provider_id,
                ProviderOperation.external_id == external_id,
                ProviderOperation.operation_type == "refund",
            )
        )
        if not operation:
            raise ProviderError(
                kind="invalid_request",
                code="refund_not_found",
                message=f"Refund operation {external_id} was not accepted by the channel.",
            )
        return ProviderResult(
            external_id=operation.external_id,
            status=operation.status,
            raw={
                "provider": self.provider_id,
                "simulated": True,
                **operation.payload_json,
            },
        )

    def query_payment(
        self,
        external_id: str,
        *,
        db: Session | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        if db is None:
            raise ProviderError(
                kind="configuration_error",
                code="simulator_store_missing",
                message="Local simulator query requires its persisted operation store.",
            )
        operation = db.scalar(
            select(ProviderOperation).where(
                ProviderOperation.provider == self.provider_id,
                ProviderOperation.external_id == external_id,
                ProviderOperation.operation_type == "payment",
            )
        )
        if not operation:
            raise ProviderError(
                kind="invalid_request",
                code="payment_not_found",
                message=f"Payment operation {external_id} was not found in the channel store.",
            )
        return ProviderResult(
            external_id=operation.external_id,
            status=operation.status,
            raw={
                "provider": self.provider_id,
                "simulated": True,
                **operation.payload_json,
            },
        )

    def verify_webhook(
        self,
        *,
        payload: bytes,
        signature: str,
        timestamp: str,
        secret: str,
        tolerance_seconds: int = 300,
    ) -> bool:
        return verify_hmac_signature(
            payload=payload,
            signature=signature,
            timestamp=timestamp,
            secret=secret or self.secret,
            tolerance_seconds=tolerance_seconds,
        )

    def settlement_records(self, **kwargs: Any) -> list[dict[str, Any]]:
        return []


def sign_webhook(
    payload: bytes,
    *,
    timestamp: str | int | None = None,
    secret: str = "local-demo-webhook-secret",
) -> tuple[str, str]:
    ts = str(timestamp if timestamp is not None else int(time.time()))
    signature = hmac.new(
        secret.encode("utf-8"),
        ts.encode("ascii") + b"." + payload,
        hashlib.sha256,
    ).hexdigest()
    return f"sha256={signature}", ts


def verify_hmac_signature(
    *,
    payload: bytes,
    signature: str,
    timestamp: str,
    secret: str,
    tolerance_seconds: int = 300,
) -> bool:
    if not signature or not timestamp or not secret:
        return False
    try:
        timestamp_value = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs(int(time.time()) - timestamp_value) > tolerance_seconds:
        return False
    expected = hmac.new(
        secret.encode("utf-8"),
        timestamp.encode("ascii") + b"." + payload,
        hashlib.sha256,
    ).hexdigest()
    candidate = signature.strip()
    if candidate.startswith("sha256="):
        candidate = candidate[7:]
    return hmac.compare_digest(candidate, expected)
