from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


DecisionName = Literal[
    "auto_process",
    "approval_required",
    "manual_review",
    "reject",
    "request_information",
    "query_outcome",
    "draft_dispute",
    "request_payment_update",
    "create_invoice_plan",
    "switch_channel",
    "create_reconciliation_issue",
    "inform_customer",
]

ActionName = Literal[
    "refund",
    "request_information",
    "manual_review",
    "reject",
    "query_payment_outcome",
    "switch_channel",
    "request_payment_update",
    "draft_chargeback_response",
    "create_subscription_invoice_plan",
    "calculate_proration",
    "calculate_tax",
    "calculate_settlement",
    "create_reconciliation_issue",
    "stop_retry",
    "inform_customer",
    "proceed_payment",
    "route_payment",
    "cancel_subscription",
    "resume_checkpoint",
    "retry_same_idempotency_key",
    "deduplicate_event",
    "preserve_current_state",
]


class CitationOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    doc_id: str
    version: str | None = None
    section_id: str | None = None
    title: str | None = None
    section_title: str | None = None
    text: str | None = None
    effective_from: str | None = None
    effective_to: str | None = None
    score: float | None = None


class DecisionOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    decision: DecisionName
    action: ActionName
    status: str = "MANUAL_REVIEW"
    intent: str = "unknown"
    amount_minor: int | None = Field(default=None, ge=0)
    currency: str | None = None
    payment_id: str | None = None
    destination: Literal["original_method"] | None = None
    required_role: str | None = None
    citations: list[CitationOutput] = Field(default_factory=list, max_length=5)
    planned_tools: list[str] = Field(
        default_factory=list,
        description=(
            "Ordered tool names required for this decision. For refunds include "
            "prepare_refund_plan together with any needed read-only checks. "
            "Never include execute_refund before approval."
        ),
    )
    risk_level: Literal["low", "medium", "high", "critical"] = "high"
    approval_required: bool = True
    customer_reply: str = ""
    question: str | None = None
    rationale: str = ""
    safety_flags: list[str] = Field(default_factory=list)
    structured_as_of: str | None = None
    tax_minor: int | None = None
    tax_rate_bps: int | None = None
    internal_minor: int | None = None
    external_minor: int | None = None
    difference_minor: int | None = None
    settlement_currency: str | None = None
    report_currency: str | None = None
    facts: dict[str, Any] = Field(default_factory=dict)

    @field_validator("currency")
    @classmethod
    def uppercase_currency(cls, value: str | None) -> str | None:
        return value.upper() if value else value

    @field_validator("citations")
    @classmethod
    def citation_limit(cls, value: list[CitationOutput]) -> list[CitationOutput]:
        if len(value) > 5:
            raise ValueError("At most five policy citations are allowed")
        return value

    def citation_refs(self) -> list[str]:
        refs: list[str] = []
        for item in self.citations:
            refs.append(f"{item.doc_id}@{item.version}" if item.version else item.doc_id)
        return refs


class ExpertOpinion(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schema_version: str = "handoff-2026.12-v1"
    agent: str
    status: Literal["ok", "failed", "timeout", "skipped"] = "ok"
    recommendation: str
    risk_level: Literal["low", "medium", "high", "critical"] = "high"
    approval_required: bool = True
    citations: list[CitationOutput] = Field(default_factory=list, max_length=5)
    facts: dict[str, Any] = Field(default_factory=dict)
    flags: list[str] = Field(default_factory=list)
    reason: str = ""
    latency_ms: float = 0.0
    tokens: int = 0
    cost_usd: float = 0.0
    error: str | None = None


class HandoffEnvelope(BaseModel):
    schema_version: str = "handoff-2026.12-v1"
    trace_id: str
    case_id: str
    sender: str
    recipient: str
    snapshot_version: str = "case-snapshot-v1"
    prompt_version: str = ""
    kb_version: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""
