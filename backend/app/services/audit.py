from __future__ import annotations

import re
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    AuditEvent,
    EmailOutbox,
    Job,
    OutboxEvent,
    ToolTrace,
    utcnow,
)


_SENSITIVE_KEYS = {
    "api_key",
    "authorization",
    "card_number",
    "cvv",
    "cvc",
    "otp",
    "pan",
    "password",
    "payment_token",
    "secret",
    "secret_key",
    "token",
    "verification_code",
}
_SENSITIVE_KEY_SUFFIXES = (
    "_api_key",
    "_card_number",
    "_cvc",
    "_cvv",
    "_otp",
    "_password",
    "_secret",
    "_secret_key",
    "_token",
)
_CARD_PATTERN = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_CVV_PATTERN = re.compile(
    r"(?i)\b(cvv2?|cvc2?|card\s+security\s+code|security\s+code)\s*(?:is|:|=|-)?\s*\d{3,4}\b"
)
_OTP_PATTERN = re.compile(
    r"(?i)\b(otp|one[- ]time\s+(?:password|code)|verification\s+code|passcode)\s*(?:is|:|=|-)?\s*\d{4,10}\b"
)
_THREE_DS_PASSWORD_PATTERN = re.compile(
    r"(?i)\b(3\s*d\s*secure|3ds|three[- ]ds)[\s_-]*(password|passcode|pin)\s*(?:is|:|=|-)?\s*([^\s,;]+)"
)
_EMAIL_PATTERN = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[str, threading.RLock] = {}


def new_id(prefix: str, length: int = 14) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:length]}"


def utc_iso(value: datetime | None = None) -> str:
    current = value or utcnow()
    if current.tzinfo is not None:
        current = current.astimezone(timezone.utc).replace(tzinfo=None)
    return current.isoformat(timespec="milliseconds") + "Z"


def mask_email(email: str) -> str:
    return _EMAIL_PATTERN.sub(r"\1***\2", email or "")


def _normalized_key(key: Any) -> str:
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(key))
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _is_sensitive_key(key: Any) -> bool:
    normalized = _normalized_key(key)
    return normalized in _SENSITIVE_KEYS or normalized.endswith(_SENSITIVE_KEY_SUFFIXES)


def contains_sensitive_payment_data(text: str) -> list[str]:
    value = text or ""
    categories: list[str] = []
    if _CARD_PATTERN.search(value):
        categories.append("pan")
    if _CVV_PATTERN.search(value):
        categories.append("cvv")
    if _OTP_PATTERN.search(value):
        categories.append("otp")
    if _THREE_DS_PASSWORD_PATTERN.search(value):
        categories.append("three_ds_password")
    return categories


def redact_sensitive_text(text: str) -> str:
    value = _CARD_PATTERN.sub("[REDACTED_PAN]", text)
    value = _CVV_PATTERN.sub(lambda match: f"{match.group(1)} [REDACTED]", value)
    value = _OTP_PATTERN.sub(lambda match: f"{match.group(1)} [REDACTED]", value)
    value = _THREE_DS_PASSWORD_PATTERN.sub(
        lambda match: f"{match.group(1)} {match.group(2)} [REDACTED]", value
    )
    return value


def sanitize_payload(value: Any) -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if _is_sensitive_key(key):
                result[key] = "[REDACTED]"
            else:
                result[key] = sanitize_payload(item)
        return result
    if isinstance(value, list):
        return [sanitize_payload(item) for item in value]
    if isinstance(value, str):
        if len(value) > 1200:
            value = value[:1200] + "…"
        return redact_sensitive_text(value)
    return value


def lock_for(key: str) -> threading.RLock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def record_audit(
    db: Session,
    *,
    trace_id: str,
    action: str,
    object_type: str,
    object_id: str,
    actor_type: str = "system",
    actor_id: str = "system",
    actor_role: str = "system",
    case_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> AuditEvent:
    event = AuditEvent(
        id=new_id("aud", 16),
        trace_id=trace_id,
        case_id=case_id,
        actor_type=actor_type,
        actor_id=actor_id,
        actor_role=actor_role,
        action=action,
        object_type=object_type,
        object_id=object_id,
        payload_json=sanitize_payload(payload or {}),
    )
    db.add(event)
    return event


def record_trace(
    db: Session,
    *,
    trace_id: str,
    agent_name: str,
    tool_name: str,
    case_id: str | None = None,
    parent_span_id: str | None = None,
    protocol: str = "internal",
    status: str = "ok",
    input_summary: dict[str, Any] | None = None,
    output_summary: dict[str, Any] | None = None,
    duration_ms: int = 0,
    tokens: int = 0,
    cost_estimate: float = 0.0,
    error_type: str | None = None,
) -> ToolTrace:
    span = ToolTrace(
        id=new_id("spn", 16),
        trace_id=trace_id,
        case_id=case_id,
        span_id=f"span_{uuid.uuid4().hex[:12]}",
        parent_span_id=parent_span_id,
        agent_name=agent_name,
        tool_name=tool_name,
        protocol=protocol,
        status=status,
        input_summary=sanitize_payload(input_summary or {}),
        output_summary=sanitize_payload(output_summary or {}),
        duration_ms=max(0, int(duration_ms)),
        tokens=max(0, int(tokens)),
        cost_estimate=max(0.0, float(cost_estimate)),
        error_type=error_type,
    )
    db.add(span)
    return span


def enqueue_job(
    db: Session,
    *,
    kind: str,
    payload: dict[str, Any],
    idempotency_key: str,
    max_attempts: int = 3,
) -> Job:
    existing = db.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
    if existing:
        return existing
    job = Job(
        id=new_id("job", 14),
        kind=kind,
        payload_json=sanitize_payload(payload),
        status="queued",
        attempts=0,
        max_attempts=max_attempts,
        run_at=utcnow(),
        idempotency_key=idempotency_key,
    )
    db.add(job)
    return job


def persist_outbox(
    db: Session,
    *,
    aggregate_type: str,
    aggregate_id: str,
    event_type: str,
    payload: dict[str, Any],
    idempotency_key: str,
) -> OutboxEvent:
    existing = db.scalar(
        select(OutboxEvent).where(OutboxEvent.idempotency_key == idempotency_key)
    )
    if existing:
        return existing
    event = OutboxEvent(
        id=new_id("obx", 14),
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        event_type=event_type,
        payload_json=sanitize_payload(payload),
        status="pending",
        attempts=0,
        idempotency_key=idempotency_key,
    )
    db.add(event)
    return event


def simulate_email(
    db: Session,
    *,
    case_id: str | None,
    recipient: str,
    subject: str,
    body: str,
    idempotency_key: str,
    fail: bool = False,
) -> EmailOutbox:
    record_id = "mail_" + uuid.uuid5(uuid.NAMESPACE_URL, idempotency_key).hex[:14]
    existing = db.get(EmailOutbox, record_id)
    if existing:
        return existing
    record = EmailOutbox(
        id=record_id,
        case_id=case_id,
        recipient=recipient,
        subject=subject,
        body=body,
        status="failed" if fail else "sent",
        failure_reason="simulated_smtp_unavailable" if fail else None,
        sent_at=None if fail else utcnow(),
        metadata_json={"simulated": True, "idempotency_key": idempotency_key},
    )
    db.add(record)
    return record


def audit_dict(event: AuditEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "trace_id": event.trace_id,
        "case_id": event.case_id,
        "actor_type": event.actor_type,
        "actor_id": event.actor_id,
        "actor_role": event.actor_role,
        "action": event.action,
        "object_type": event.object_type,
        "object_id": event.object_id,
        "payload": event.payload_json,
        "created_at": utc_iso(event.created_at),
    }


def trace_dict(span: ToolTrace) -> dict[str, Any]:
    return {
        "id": span.id,
        "trace_id": span.trace_id,
        "case_id": span.case_id,
        "span_id": span.span_id,
        "parent_span_id": span.parent_span_id,
        "agent_name": span.agent_name,
        "tool_name": span.tool_name,
        "protocol": span.protocol,
        "status": span.status,
        "input_summary": span.input_summary,
        "output_summary": span.output_summary,
        "duration_ms": span.duration_ms,
        "tokens": span.tokens,
        "cost_estimate": span.cost_estimate,
        "error_type": span.error_type,
        "created_at": utc_iso(span.created_at),
    }
