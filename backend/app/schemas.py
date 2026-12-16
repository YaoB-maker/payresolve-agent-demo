from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=160)
    password: str = Field(min_length=1, max_length=256)


class ScenarioStartRequest(BaseModel):
    reset: bool = False


class CaseMessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    role: Literal["customer", "operator"] | None = None


class CaseRunRequest(BaseModel):
    max_duration_ms: int | None = Field(default=None, ge=1, le=3_600_000)


class ReasonRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)


class RequiredReasonRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)


class FaultRequest(BaseModel):
    fault_type: str | None = Field(default=None, max_length=80)


class ResumeRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class CaseCancelRequest(BaseModel):
    reason: str = Field(default="operator_cancelled", max_length=500)


class HandoffRequest(BaseModel):
    to_role: Literal["operator", "risk", "release", "audit"] | str
    note: str = Field(default="", max_length=1000)


class MemoryRequest(BaseModel):
    key: str = Field(min_length=1, max_length=80)
    value: str = Field(min_length=1, max_length=120)
    confirmed: bool = True


class RefundCreateRequest(BaseModel):
    amount_minor: int = Field(ge=1)
    currency: str = Field(min_length=3, max_length=8)
    reason: str = Field(min_length=1, max_length=240)
    idempotency_key: str | None = Field(default=None, max_length=200)
    fee_minor: int = Field(default=0, ge=0)
    fee_bearer: Literal["merchant", "customer"] = "merchant"
    fault_type: str | None = Field(default=None, max_length=80)
    case_id: str | None = Field(default=None, max_length=64)


class SubscriptionRenewRequest(BaseModel):
    fault_type: str | None = Field(default=None, max_length=80)
    as_of: datetime | None = None


class SubscriptionRetryRequest(BaseModel):
    fault_type: str | None = Field(default=None, max_length=80)
    as_of: datetime | None = None


class ChangePlanRequest(BaseModel):
    plan_code: str = Field(min_length=1, max_length=64)
    effective: Literal["immediate", "period_end"] = "immediate"
    amount_minor: int | None = Field(default=None, ge=1)
    plan_name: str | None = Field(default=None, max_length=120)
    billing_cycle: Literal["month", "year"] | None = None


class CancelSubscriptionRequest(BaseModel):
    immediate: bool = False
    reason: str = Field(default="", max_length=500)


class ThreeDSRequest(BaseModel):
    outcome: Literal["success", "failed", "abandoned", "timeout"]
    event_id: str | None = Field(default=None, max_length=120)


class TaxQuoteRequest(BaseModel):
    region: str = Field(min_length=2, max_length=16)
    category: str = Field(min_length=1, max_length=60)
    subtotal_minor: int = Field(ge=0)
    currency: str = Field(min_length=3, max_length=8)
    as_of: datetime | None = None


class OrchestrationRouteRequest(BaseModel):
    region: str = Field(min_length=2, max_length=16)
    currency: str = Field(min_length=3, max_length=8)
    risk_level: Literal["low", "medium", "high"] = "low"
    amount_minor: int = Field(default=0, ge=0)
    order_id: str | None = Field(default=None, max_length=64)


class ProviderHealthRequest(BaseModel):
    status: Literal["healthy", "degraded", "unavailable", "unverified"]
    reason: str = Field(default="", max_length=240)
    error_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    latency_ms: int = Field(default=0, ge=0)


class DisputeDraftRequest(BaseModel):
    tone: str = Field(default="formal", max_length=32)


class DisputeSubmitRequest(BaseModel):
    note: str = Field(default="", max_length=2000)
    reviewed: bool | None = None


class DisputeOutcomeRequest(BaseModel):
    outcome: Literal["won", "lost"]
    note: str = Field(default="", max_length=2000)


class ReconciliationResolveRequest(BaseModel):
    note: str = Field(min_length=1, max_length=2000)
    action: Literal["acknowledge", "compensate"] = "acknowledge"


class ReconciliationRematchRequest(BaseModel):
    note: str = Field(default="triggered_rematch", max_length=500)


class SettlementBatchImportItem(BaseModel):
    reference: str = Field(min_length=1, max_length=100)
    provider: str = Field(default="local_simulator", max_length=40)
    original_currency: str | None = Field(default=None, max_length=8)
    currency: str | None = Field(default=None, max_length=8)
    settlement_currency: str | None = Field(default=None, max_length=8)
    report_currency: str | None = Field(default=None, max_length=8)
    gross_original_minor: int | None = Field(default=None, ge=0)
    gross_amount_minor: int | None = Field(default=None, ge=0)
    gross_minor: int | None = Field(default=None, ge=0)
    fee_minor: int | None = Field(default=None, ge=0)
    fees_minor: int | None = Field(default=None, ge=0)
    net_minor: int | None = Field(default=None, ge=0)
    actual_net_minor: int | None = Field(default=None, ge=0)
    reported_net_minor: int | None = Field(default=None, ge=0)
    reported_fee_minor: int | None = Field(default=None, ge=0)
    reported_gross_minor: int | None = Field(default=None, ge=0)
    fx_rate: float | None = Field(default=None, gt=0)
    exchange_rate: float | None = Field(default=None, gt=0)
    fx_rate_source: str | None = Field(default=None, max_length=100)
    fx_effective_at: datetime | str | None = None
    settled_at: datetime | str | None = None
    settlement_date: datetime | str | None = None
    fx_rounding: str = Field(default="half_up", max_length=40)
    fx_direction: str | None = Field(default=None, max_length=40)
    status: str | None = Field(default=None, max_length=24)
    acquiring_id: str | None = Field(default=None, max_length=64)
    payment_id: str | None = Field(default=None, max_length=64)
    payment_ids: list[str] | str | None = None
    metadata: dict[str, Any] | None = None
    source: str | None = Field(default=None, max_length=120)


class SettlementImportRequest(BaseModel):
    batches: list[SettlementBatchImportItem] = Field(min_length=1, max_length=500)
    source: str | None = Field(default=None, max_length=120)


class ReleaseCanaryRequest(BaseModel):
    version: str = Field(min_length=1, max_length=40)
    traffic_percent: int = Field(default=10, ge=1, le=100)


class ReleaseRollbackRequest(BaseModel):
    reason: str = Field(default="manual_rollback", min_length=1, max_length=2000)


class FeatureFlagUpdateRequest(BaseModel):
    enabled: bool | None = None
    rollout_percent: int | None = Field(default=None, ge=0, le=100)
    target: dict[str, Any] | None = None


class FeatureFlagEvaluateRequest(BaseModel):
    user_id: str | None = Field(default=None, max_length=80)
    case_id: str | None = Field(default=None, max_length=64)
    customer_id: str | None = Field(default=None, max_length=64)


class AdminResetRequest(BaseModel):
    confirm: bool = True


class BackupCreateRequest(BaseModel):
    label: str | None = Field(default=None, max_length=80)


class BackupRestoreRequest(BaseModel):
    reason: str = Field(default="manual_restore", min_length=1, max_length=500)


class DatabaseRestoreDrillRequest(BaseModel):
    label: str | None = Field(default=None, max_length=80)


class QueueBacklogDrillRequest(BaseModel):
    count: int = Field(default=8, ge=1, le=50)


class MemoryResetRequest(BaseModel):
    customer_id: str | None = Field(default=None, max_length=64)
    case_id: str | None = Field(default=None, max_length=64)


class EmptyRequest(BaseModel):
    metadata: dict[str, Any] | None = None
