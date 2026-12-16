from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import re
import time
from typing import Any, Iterator

from ..domain.runbook import runbook_href
from .store import AgentStore, new_id, utc_now_iso


ROOT_CAUSES = {
    "model_hallucination",
    "context_or_memory_error",
    "prompt_regression",
    "tool_failure",
    "state_machine_blocked",
    "queue_infrastructure",
    "external_channel",
    "human_wait",
}

ALERT_TYPES = {
    "webhook_signature_failure",
    "queue_backlog",
    "dead_letter",
    "tool_failure",
    "case_state_stalled",
    "multi_agent_conflict",
    "duplicate_financial_action",
    "latency_exceeded",
    "cost_exceeded",
    "mcp_auth_failure",
    "mcp_disconnected",
}

ALERT_RUNBOOKS = {
    alert_type: runbook_href(alert_type) for alert_type in ALERT_TYPES
}

SENSITIVE_KEY_NAMES = {
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "cvv",
    "cvc",
    "otp",
    "password",
    "secret",
    "session",
    "token",
    "key",
}

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PAN_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_SECRET_RE = re.compile(
    r"(?i)(?:sk-[a-z0-9_-]{8,}|ghp_[a-z0-9]{10,}|bearer\s+[a-z0-9._-]{8,})"
)
_OTP_RE = re.compile(r"(?i)\b(?:otp|cvv|cvc|3ds\s*(?:code|password))\s*[:=]?\s*\d{3,8}\b")


def redact_text(value: Any, *, limit: int | None = None) -> str:
    text = "" if value is None else str(value)
    text = _SECRET_RE.sub("[REDACTED_SECRET]", text)
    text = _PAN_RE.sub("[REDACTED_PAN]", text)
    text = _OTP_RE.sub("[REDACTED_AUTH]", text)
    text = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    if limit is not None and len(text) > limit:
        return text[: max(0, limit - 1)] + "…"
    return text


def redact_data(value: Any, *, depth: int = 0) -> Any:
    if depth > 8:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            normalized = str(key).strip().lower().replace("-", "_")
            if normalized in SENSITIVE_KEY_NAMES or normalized.endswith("_token"):
                redacted[str(key)] = "[REDACTED]"
            else:
                redacted[str(key)] = redact_data(item, depth=depth + 1)
        return redacted
    if isinstance(value, (list, tuple)):
        return [redact_data(item, depth=depth + 1) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def summarize_payload(value: Any, *, limit: int = 320) -> str:
    """Return a short, redacted summary; never store raw sensitive payloads in traces."""
    if value is None:
        return ""
    if isinstance(value, str):
        return redact_text(value, limit=limit)
    try:
        text = json.dumps(redact_data(value), ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = redact_text(value)
    return redact_text(text, limit=limit)


def classify_root_cause(category: str | None, detail: str = "") -> str:
    normalized = (category or "").strip().lower()
    aliases = {
        "model": "model_hallucination",
        "hallucination": "model_hallucination",
        "invalid_model_output": "model_hallucination",
        "context": "context_or_memory_error",
        "memory": "context_or_memory_error",
        "prompt": "prompt_regression",
        "tool": "tool_failure",
        "mcp": "tool_failure",
        "agent_timeout": "tool_failure",
        "state": "state_machine_blocked",
        "stalled": "state_machine_blocked",
        "queue": "queue_infrastructure",
        "infrastructure": "queue_infrastructure",
        "channel": "external_channel",
        "webhook": "external_channel",
        "human": "human_wait",
        "approval": "human_wait",
    }
    if normalized in ROOT_CAUSES:
        return normalized
    if normalized in aliases:
        return aliases[normalized]
    lowered = detail.lower()
    if any(word in lowered for word in ("schema", "json", "hallucinat", "模型格式", "无依据")):
        return "model_hallucination"
    if any(word in lowered for word in ("context", "memory", "上下文", "记忆")):
        return "context_or_memory_error"
    if any(word in lowered for word in ("prompt", "提示词", "回归")):
        return "prompt_regression"
    if any(word in lowered for word in ("mcp", "tool", "工具", "timeout", "超时")):
        return "tool_failure"
    if any(word in lowered for word in ("state", "stalled", "状态", "停滞")):
        return "state_machine_blocked"
    if any(word in lowered for word in ("queue", "redis", "worker", "队列", "死信")):
        return "queue_infrastructure"
    if any(word in lowered for word in ("channel", "webhook", "provider", "渠道", "回调")):
        return "external_channel"
    if any(word in lowered for word in ("waiting", "waiting_approval", "审批", "人工")):
        return "human_wait"
    return "tool_failure"


class TraceBuilder:
    """Builds parent/child execution traces and persists redacted summaries."""

    def __init__(
        self,
        *,
        store: AgentStore | None = None,
        trace_id: str | None = None,
        root_agent: str = "coordinator",
        case_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ):
        self.store = store
        self.id = trace_id or new_id("trace")
        self.root_agent = root_agent
        self.case_id = case_id
        self.metadata = redact_data(metadata or {})
        self.status = "running"
        self.root_cause: str | None = None
        self.spans: list[dict[str, Any]] = []
        self._started_perf = time.perf_counter()
        self.started_at = utc_now_iso()
        self.finished_at: str | None = None

    def start_span(
        self,
        *,
        agent: str,
        tool: str | None = None,
        kind: str = "agent",
        parent_id: str | None = None,
        input_summary: Any = None,
        status: str = "running",
    ) -> str:
        span_id = new_id("span")
        self.spans.append(
            {
                "id": span_id,
                "parent_id": parent_id,
                "agent": agent,
                "tool": tool,
                "kind": kind,
                "status": status,
                "duration_ms": 0,
                "input_summary": summarize_payload(input_summary),
                "output_summary": "",
                "error": None,
                "root_cause": None,
                "tokens": 0,
                "cost_usd": 0.0,
                "started_at": utc_now_iso(),
                "finished_at": None,
                "_started_perf": time.perf_counter(),
            }
        )
        return span_id

    def finish_span(
        self,
        span_id: str,
        *,
        status: str = "ok",
        output_summary: Any = None,
        error: str | None = None,
        root_cause: str | None = None,
        tokens: int = 0,
        cost_usd: float = 0.0,
        duration_ms: float | None = None,
    ) -> dict[str, Any]:
        span = next((item for item in self.spans if item["id"] == span_id), None)
        if span is None:
            raise KeyError(f"Trace span not found: {span_id}")
        elapsed = (
            float(duration_ms)
            if duration_ms is not None
            else round((time.perf_counter() - span.pop("_started_perf", time.perf_counter())) * 1000, 2)
        )
        span.pop("_started_perf", None)
        span.update(
            status=status,
            duration_ms=elapsed,
            output_summary=summarize_payload(output_summary),
            error=redact_text(error) if error else None,
            root_cause=root_cause or (classify_root_cause(None, error) if error else None),
            tokens=int(tokens or 0),
            cost_usd=round(float(cost_usd or 0.0), 8),
            finished_at=utc_now_iso(),
        )
        return span

    @contextmanager
    def span(
        self,
        *,
        agent: str,
        tool: str | None = None,
        kind: str = "agent",
        parent_id: str | None = None,
        input_summary: Any = None,
    ) -> Iterator[dict[str, Any]]:
        span_id = self.start_span(
            agent=agent,
            tool=tool,
            kind=kind,
            parent_id=parent_id,
            input_summary=input_summary,
        )
        holder: dict[str, Any] = {
            "id": span_id,
            "status": "ok",
            "output_summary": None,
            "error": None,
            "root_cause": None,
            "tokens": 0,
            "cost_usd": 0.0,
            "duration_ms": None,
        }
        try:
            yield holder
        except Exception as exc:
            holder["status"] = "error"
            holder["error"] = f"{type(exc).__name__}: {exc}"
            holder["root_cause"] = classify_root_cause(None, str(exc))
            self.finish_span(span_id, **holder)
            raise
        else:
            self.finish_span(span_id, **holder)

    def complete(
        self,
        *,
        status: str = "completed",
        root_cause: str | None = None,
        duration_ms: float | None = None,
    ) -> dict[str, Any]:
        self.status = status
        self.root_cause = root_cause
        now_perf = time.perf_counter()
        elapsed = (
            float(duration_ms)
            if duration_ms is not None
            else round((now_perf - self._started_perf) * 1000, 2)
        )
        self.finished_at = utc_now_iso()
        record = self.as_dict(duration_ms=elapsed)
        if self.store is not None:
            self.save()
        return record

    def as_dict(self, *, duration_ms: float | None = None) -> dict[str, Any]:
        if duration_ms is None:
            if self.finished_at:
                try:
                    start = datetime.fromisoformat(self.started_at)
                    end = datetime.fromisoformat(self.finished_at)
                    duration_ms = round((end - start).total_seconds() * 1000, 2)
                except ValueError:
                    duration_ms = round(time.perf_counter() - self._started_perf, 3) * 1000
            else:
                duration_ms = round((time.perf_counter() - self._started_perf) * 1000, 2)
        total_tokens = sum(int(item.get("tokens", 0)) for item in self.spans)
        total_cost = round(sum(float(item.get("cost_usd", 0.0)) for item in self.spans), 8)
        clean_spans = []
        for item in self.spans:
            entry = dict(item)
            entry.pop("_started_perf", None)
            clean_spans.append(entry)
        return {
            "id": self.id,
            "case_id": self.case_id,
            "status": self.status,
            "root_agent": self.root_agent,
            "metadata": self.metadata,
            "root_cause": self.root_cause,
            "duration_ms": round(float(duration_ms), 2),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "total_tokens": total_tokens,
            "estimated_cost_usd": total_cost,
            "spans": clean_spans,
        }

    def save(self) -> dict[str, Any]:
        if self.store is None:
            return self.as_dict()
        record = self.as_dict()
        with self.store.locked() as state:
            traces = state.setdefault("traces", {})
            traces[self.id] = record
            if len(traces) > 300:
                ordered = sorted(
                    traces.items(),
                    key=lambda pair: pair[1].get("started_at", ""),
                    reverse=True,
                )
                state["traces"] = dict(ordered[:300])
        return record


class TraceRepository:
    def __init__(self, store: AgentStore):
        self.store = store

    def get(self, trace_id: str) -> dict[str, Any]:
        trace = self.store.read().get("traces", {}).get(trace_id)
        if trace is None:
            raise KeyError(f"Trace not found: {trace_id}")
        return trace

    def list(self, *, limit: int = 50) -> list[dict[str, Any]]:
        traces = list(self.store.read().get("traces", {}).values())
        traces.sort(key=lambda item: item.get("started_at", ""), reverse=True)
        return traces[: max(1, min(limit, 200))]


class AlertService:
    """Creates deduplicated alerts, links them to traces/runbooks, and supports acknowledgement."""

    def __init__(self, store: AgentStore):
        self.store = store

    @staticmethod
    def _validate_type(alert_type: str) -> str:
        if alert_type not in ALERT_TYPES:
            raise ValueError(
                f"Unsupported alert type '{alert_type}'. Allowed: {', '.join(sorted(ALERT_TYPES))}"
            )
        return alert_type

    def trigger(
        self,
        *,
        alert_type: str,
        severity: str = "high",
        message: str,
        case_id: str | None = None,
        trace_id: str | None = None,
        span_id: str | None = None,
        root_cause: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        alert_type = self._validate_type(alert_type)
        severity = severity if severity in {"low", "medium", "high", "critical"} else "high"
        cause = classify_root_cause(root_cause, message)
        safe_detail = redact_data(detail or {})
        now = utc_now_iso()
        with self.store.locked() as state:
            alerts = state.setdefault("alerts", [])
            existing = next(
                (
                    item
                    for item in alerts
                    if item.get("status") == "open"
                    and item.get("type") == alert_type
                    and item.get("case_id") == case_id
                    and item.get("trace_id") == trace_id
                    and item.get("span_id") == span_id
                ),
                None,
            )
            if existing:
                existing["occurrences"] = int(existing.get("occurrences", 1)) + 1
                existing["last_seen_at"] = now
                existing["message"] = redact_text(message)
                existing["detail"] = safe_detail
                existing["severity"] = severity
                self.store.append_audit(
                    state,
                    action="alert.deduplicated",
                    actor="monitor",
                    detail={"alert_id": existing["id"], "type": alert_type},
                )
                return dict(existing)
            alert = {
                "id": new_id("alert"),
                "type": alert_type,
                "severity": severity,
                "status": "open",
                "message": redact_text(message),
                "case_id": case_id,
                "trace_id": trace_id,
                "span_id": span_id,
                "root_cause": cause,
                "runbook": ALERT_RUNBOOKS[alert_type],
                "suggested_action": self._suggested_action(alert_type),
                "detail": safe_detail,
                "occurrences": 1,
                "notification": {"channel": "local_inbox", "delivered": True},
                "created_at": now,
                "updated_at": now,
                "acknowledged_at": None,
                "acknowledged_by": None,
                "acknowledgement_note": None,
            }
            alerts.append(alert)
            self.store.append_audit(
                state,
                action="alert.triggered",
                actor="monitor",
                detail={"alert_id": alert["id"], "type": alert_type, "severity": severity},
            )
            return dict(alert)

    @staticmethod
    def _suggested_action(alert_type: str) -> str:
        actions = {
            "webhook_signature_failure": "核对签名密钥、原始载荷与渠道时间戳，禁止跳过验签。",
            "queue_backlog": "检查 Worker 心跳与 Redis 队列长度，扩容或恢复 Worker 后重放。",
            "dead_letter": "检查死信原因和幂等键，修复后从检查点安全重放。",
            "tool_failure": "检查工具超时与参数，确认没有副作用后再重试或转人工。",
            "case_state_stalled": "核对状态机最后迁移和租约，从检查点恢复且避免重复资金动作。",
            "multi_agent_conflict": "保留双方结构化意见并升级人工复核，禁止静默覆盖。",
            "duplicate_financial_action": "冻结同一幂等键下后续写入，查询渠道结果并人工核对。",
            "latency_exceeded": "查看慢 Span 与外部耗时，必要时切换降级路径。",
            "cost_exceeded": "检查 Token 用量与重试次数，限制上下文并审阅 Prompt。",
            "mcp_auth_failure": "核对本地 MCP 令牌与角色范围，失败时降级到受控本地工具或人工。",
            "mcp_disconnected": "检查本地 MCP 服务状态，使用只读快照降级且不执行资金写入。",
        }
        return actions[alert_type]

    def list(
        self,
        *,
        status: str | None = None,
        alert_type: str | None = None,
        case_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        alerts = list(self.store.read().get("alerts", []))
        if status:
            alerts = [item for item in alerts if item.get("status") == status]
        if alert_type:
            alerts = [item for item in alerts if item.get("type") == alert_type]
        if case_id:
            alerts = [item for item in alerts if item.get("case_id") == case_id]
        alerts.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return alerts[: max(1, min(limit, 500))]

    def ack(self, alert_id: str, *, actor: str = "operator", note: str = "") -> dict[str, Any]:
        with self.store.locked() as state:
            alerts = state.setdefault("alerts", [])
            alert = next((item for item in alerts if item.get("id") == alert_id), None)
            if alert is None:
                raise KeyError(f"Alert not found: {alert_id}")
            if alert.get("status") == "acknowledged":
                return dict(alert)
            alert["status"] = "acknowledged"
            alert["acknowledged_at"] = utc_now_iso()
            alert["acknowledged_by"] = actor
            alert["acknowledgement_note"] = redact_text(note, limit=300)
            alert["updated_at"] = alert["acknowledged_at"]
            self.store.append_audit(
                state,
                action="alert.acknowledged",
                actor=actor,
                detail={"alert_id": alert_id},
            )
            return dict(alert)

    def get(self, alert_id: str) -> dict[str, Any]:
        alert = next(
            (item for item in self.store.read().get("alerts", []) if item.get("id") == alert_id),
            None,
        )
        if alert is None:
            raise KeyError(f"Alert not found: {alert_id}")
        return alert
