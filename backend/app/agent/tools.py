from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
from datetime import date, datetime
import hashlib
import json
import time
from typing import Any, Callable

from .observability import AlertService, TraceBuilder, redact_data, redact_text, summarize_payload
from .policies import PolicyRepository
from .store import AgentStore, new_id, utc_now_iso


TOOL_SCHEMA_VERSION = "tools-2026.12-v1"
RULES_VERSION = "rules-2026.12-v1"
HANDOFF_SCHEMA_VERSION = "handoff-2026.12-v1"
AUTO_REFUND_THRESHOLD_MINOR = {"USD": 5000, "EUR": 4500}
DELIVERY_DECISION_VERSION = "decision-schema-v1"

CHANNEL_CAPABILITIES = {
    "stripe": {
        "regions": ["US", "EU", "FR"],
        "currencies": ["USD", "EUR"],
        "supports_3ds": True,
        "supports_chargeback": True,
    },
    "paypal": {
        "regions": ["US", "EU", "FR"],
        "currencies": ["USD", "EUR"],
        "supports_3ds": True,
        "supports_chargeback": True,
    },
    "adyen": {
        "regions": ["US", "EU", "FR"],
        "currencies": ["USD", "EUR"],
        "supports_3ds": True,
        "supports_chargeback": True,
    },
    "airwallex": {
        "regions": ["US", "EU", "FR"],
        "currencies": ["USD", "EUR"],
        "supports_3ds": True,
        "supports_chargeback": True,
    },
    "checkout_com": {
        "regions": ["US", "EU", "FR"],
        "currencies": ["USD", "EUR"],
        "supports_3ds": True,
        "supports_chargeback": True,
    },
}


def canonical_hash(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


@dataclass
class ToolContext:
    case_id: str = ""
    customer_id: str = ""
    role: str = "operator"
    caller_agent: str = "coordinator"
    case_context: dict[str, Any] = field(default_factory=dict)
    allowed_case_id: str | None = None
    approved: bool = False
    approved_plan_hash: str | None = None
    idempotency_key: str | None = None
    dry_run: bool = False
    trace: TraceBuilder | None = None
    parent_span_id: str | None = None

    def scoped_case(self, supplied_case_id: str | None = None) -> str:
        scoped = self.allowed_case_id or self.case_id
        if supplied_case_id and scoped and supplied_case_id != scoped:
            raise PermissionError("Tool call cannot cross the bound case scope")
        return scoped or supplied_case_id or ""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    read_only: bool
    allowed_agents: frozenset[str]
    allowed_roles: frozenset[str]
    handler: Callable[[dict[str, Any], ToolContext], dict[str, Any]]
    version: str = TOOL_SCHEMA_VERSION
    mcp_exposed: bool = True

    def public_schema(self, *, mcp: bool = False) -> dict[str, Any]:
        result = {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {
                "readOnlyHint": self.read_only,
                "destructiveHint": not self.read_only,
                "version": self.version,
            },
        }
        if not mcp:
            result["allowed_agents"] = sorted(self.allowed_agents)
            result["allowed_roles"] = sorted(self.allowed_roles)
            result["read_only"] = self.read_only
            result["mcp_exposed"] = self.mcp_exposed
            result["version"] = self.version
        return result


def _require_string(args: dict[str, Any], name: str, *, min_length: int = 1) -> str:
    value = args.get(name)
    if not isinstance(value, str) or len(value.strip()) < min_length:
        raise ValueError(f"Argument '{name}' must be a non-empty string")
    return value.strip()


def _optional_string(args: dict[str, Any], name: str, *, max_length: int = 120) -> str | None:
    value = args.get(name)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError(f"Argument '{name}' must be a string")
    cleaned = value.strip()
    if len(cleaned) > max_length:
        raise ValueError(f"Argument '{name}' exceeds {max_length} characters")
    return cleaned


def _require_int(
    args: dict[str, Any],
    name: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    value = args.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Argument '{name}' must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"Argument '{name}' must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"Argument '{name}' must be <= {maximum}")
    return value


def _parse_date(value: str | None, *, default: date | None = None) -> date:
    if not value:
        return default or date.today()
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError("Date must use YYYY-MM-DD format") from exc


def compute_refund_plan_hash(
    *,
    case_id: str,
    payment_id: str,
    amount_minor: int,
    currency: str,
    destination: str,
    evidence_version: str,
) -> str:
    return canonical_hash(
        {
            "case_id": case_id,
            "payment_id": payment_id,
            "amount_minor": int(amount_minor),
            "currency": currency.upper(),
            "destination": destination,
            "evidence_version": evidence_version,
        }
    )


class ToolRegistry:
    """Versioned tool registry with role, case-scope and write-gate enforcement."""

    def __init__(
        self,
        store: AgentStore,
        policy_repo: PolicyRepository | None = None,
        *,
        runtime_versions: dict[str, Any] | None = None,
    ):
        self.store = store
        self.policy_repo = policy_repo or PolicyRepository(store=store)
        if runtime_versions is None:
            from .governance import resolve_runtime_versions

            runtime_versions = resolve_runtime_versions(store)
        runtime_versions = runtime_versions or {}
        rules = runtime_versions.get("rules") or {}
        self.rule_version = str(rules.get("version") or RULES_VERSION)
        thresholds = rules.get("auto_refund_threshold_minor")
        self.auto_refund_threshold_minor = {
            str(key).upper(): int(value)
            for key, value in (
                thresholds
                if isinstance(thresholds, dict)
                else AUTO_REFUND_THRESHOLD_MINOR
            ).items()
        }
        self.default_threshold_minor = int(rules.get("default_threshold_minor") or 4000)
        tool_schema = runtime_versions.get("tool_schema") or {}
        self._tool_schema_version = str(
            tool_schema.get("version") or TOOL_SCHEMA_VERSION
        )
        self._tool_overrides = dict(
            (tool_schema.get("payload") or {}).get("tool_overrides") or {}
        )
        self._tools: dict[str, ToolSpec] = {}
        self._register_defaults()
        self._apply_runtime_schema()

    @property
    def version(self) -> str:
        return self._tool_schema_version

    def _apply_runtime_schema(self) -> None:
        updated: dict[str, ToolSpec] = {}
        for name, spec in self._tools.items():
            override = self._tool_overrides.get(name)
            changes: dict[str, Any] = {"version": self._tool_schema_version}
            if isinstance(override, dict):
                if isinstance(override.get("description"), str) and override["description"].strip():
                    changes["description"] = override["description"].strip()
                if isinstance(override.get("input_schema"), dict):
                    changes["input_schema"] = copy.deepcopy(override["input_schema"])
            updated[name] = replace(spec, **changes)
        self._tools = updated

    def _register_defaults(self) -> None:
        read_agents = frozenset({"coordinator", "evidence_agent", "risk_agent", "mcp_client"})
        all_roles = frozenset({"operator", "risk", "finance", "release", "audit", "admin"})
        write_roles = frozenset({"operator", "risk", "finance", "admin"})

        self.register(
            ToolSpec(
                name="search_policy",
                description=(
                    "Search published, currently effective policy sections using hybrid vector, "
                    "keyword and regional metadata filters. Returns at most five citations."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "minLength": 2},
                        "as_of": {"type": "string", "description": "ISO date YYYY-MM-DD"},
                        "region": {"type": "string"},
                        "channel": {"type": "string"},
                        "currency": {"type": "string"},
                        "category": {"type": "string"},
                        "top_k": {"type": "integer", "minimum": 1, "maximum": 5, "default": 5},
                    },
                    "required": ["query"],
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._search_policy,
            )
        )
        self.register(
            ToolSpec(
                name="get_case_snapshot",
                description=(
                    "Return a desensitized snapshot of the case bound to this run. "
                    "Other cases and credential fields are never returned."
                ),
                input_schema={
                    "type": "object",
                    "properties": {"case_id": {"type": "string"}},
                    "additionalProperties": False,
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._get_case_snapshot,
            )
        )
        self.register(
            ToolSpec(
                name="risk_preview",
                description=(
                    "Evaluate deterministic risk signals and approval thresholds for the bound case. "
                    "Returns evidence, never an irreversible write."
                ),
                input_schema={
                    "type": "object",
                    "properties": {"case_id": {"type": "string"}},
                    "additionalProperties": False,
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._risk_preview,
            )
        )
        self.register(
            ToolSpec(
                name="check_channel_health",
                description="Read the local simulated health snapshot and capabilities for a payment channel.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "channel": {"type": "string"},
                        "region": {"type": "string"},
                        "currency": {"type": "string"},
                    },
                    "required": ["channel"],
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._check_channel_health,
            )
        )
        self.register(
            ToolSpec(
                name="calculate_tax",
                description="Calculate a local simulated tax snapshot by region, category, currency and date.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "region": {"type": "string"},
                        "currency": {"type": "string"},
                        "subtotal_minor": {"type": "integer", "minimum": 0},
                        "product_category": {"type": "string"},
                        "as_of": {"type": "string"},
                    },
                    "required": ["region", "currency", "subtotal_minor"],
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._calculate_tax,
            )
        )
        self.register(
            ToolSpec(
                name="calculate_proration",
                description="Calculate a local simulated subscription proration snapshot without billing writes.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "current_price_minor": {"type": "integer", "minimum": 0},
                        "new_price_minor": {"type": "integer", "minimum": 0},
                        "period_days": {"type": "integer", "minimum": 1},
                        "remaining_days": {"type": "integer", "minimum": 0},
                        "currency": {"type": "string"},
                    },
                    "required": [
                        "current_price_minor",
                        "new_price_minor",
                        "period_days",
                        "remaining_days",
                        "currency",
                    ],
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._calculate_proration,
            )
        )
        self.register(
            ToolSpec(
                name="query_payment_outcome",
                description="Query the simulated channel outcome for an uncertain payment or refund request.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "payment_id": {"type": "string"},
                        "channel_request_id": {"type": "string"},
                    },
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._query_payment_outcome,
            )
        )
        self.register(
            ToolSpec(
                name="reconciliation_preview",
                description=(
                    "Compare internal and external minor-unit amounts and return a difference preview. "
                    "Never changes the ledger."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "internal_minor": {"type": "integer"},
                        "external_minor": {"type": "integer"},
                        "currency": {"type": "string"},
                    },
                    "required": ["internal_minor", "external_minor", "currency"],
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._reconciliation_preview,
            )
        )
        self.register(
            ToolSpec(
                name="prepare_refund_plan",
                description="Prepare a versioned refund plan and deterministic plan hash; performs no write.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "payment_id": {"type": "string"},
                        "amount_minor": {"type": "integer", "minimum": 1},
                        "currency": {"type": "string"},
                        "destination": {"type": "string"},
                        "evidence_version": {"type": "string"},
                    },
                    "required": [
                        "payment_id",
                        "amount_minor",
                        "currency",
                        "destination",
                        "evidence_version",
                    ],
                },
                read_only=False,
                allowed_agents=frozenset({"coordinator"}),
                allowed_roles=write_roles,
                handler=self._prepare_refund_plan,
                mcp_exposed=False,
            )
        )
        self.register(
            ToolSpec(
                name="execute_refund",
                description=(
                    "Execute an approved or threshold-eligible refund through the local simulator. "
                    "Only the coordinator may call it; repeated idempotency keys have zero side effects."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "payment_id": {"type": "string"},
                        "amount_minor": {"type": "integer", "minimum": 1},
                        "currency": {"type": "string"},
                        "destination": {"type": "string"},
                        "evidence_version": {"type": "string"},
                        "plan_hash": {"type": "string"},
                        "idempotency_key": {"type": "string"},
                    },
                    "required": [
                        "payment_id",
                        "amount_minor",
                        "currency",
                        "destination",
                        "evidence_version",
                        "plan_hash",
                        "idempotency_key",
                    ],
                },
                read_only=False,
                allowed_agents=frozenset({"coordinator"}),
                allowed_roles=write_roles,
                handler=self._execute_refund,
                mcp_exposed=False,
            )
        )
        self.register(
            ToolSpec(
                name="create_reconciliation_issue",
                description=(
                    "Create a local reconciliation issue for an exact difference. Does not adjust ledger entries."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "issue_type": {"type": "string"},
                        "internal_minor": {"type": "integer"},
                        "external_minor": {"type": "integer"},
                        "currency": {"type": "string"},
                        "reference": {"type": "string"},
                    },
                    "required": [
                        "issue_type",
                        "internal_minor",
                        "external_minor",
                        "currency",
                        "reference",
                    ],
                },
                read_only=False,
                allowed_agents=frozenset({"coordinator"}),
                allowed_roles=write_roles,
                handler=self._create_reconciliation_issue,
                mcp_exposed=False,
            )
        )
        self.register(
            ToolSpec(
                name="plan_payment_method_update",
                description=(
                    "Prepare a secure payment-method update request for a 3DS or renewal failure. "
                    "Does not ask for card data or capture a payment."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "payment_id": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": ["reason"],
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._plan_payment_method_update,
                mcp_exposed=False,
            )
        )
        self.register(
            ToolSpec(
                name="draft_dispute_evidence",
                description=(
                    "Assemble a chargeback evidence and English response draft for human review. "
                    "Never submits to a card network or channel."
                ),
                input_schema={
                    "type": "object",
                    "properties": {"case_id": {"type": "string"}},
                    "additionalProperties": False,
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._draft_dispute_evidence,
                mcp_exposed=False,
            )
        )
        self.register(
            ToolSpec(
                name="plan_subscription_change",
                description=(
                    "Build an immutable new-invoice plan for renewal, upgrade, downgrade or cancellation "
                    "without modifying historical invoices."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "change_type": {"type": "string"},
                        "currency": {"type": "string"},
                        "current_price_minor": {"type": "integer", "minimum": 0},
                        "new_price_minor": {"type": "integer", "minimum": 0},
                        "period_days": {"type": "integer", "minimum": 1},
                        "remaining_days": {"type": "integer", "minimum": 0},
                        "region": {"type": "string"},
                        "product_category": {"type": "string"},
                    },
                    "required": ["change_type", "currency"],
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._plan_subscription_change,
                mcp_exposed=False,
            )
        )
        self.register(
            ToolSpec(
                name="plan_channel_failover",
                description=(
                    "Determine whether a channel switch is allowed. Unknown outcomes must be queried "
                    "first; captured attempts can never be failed over."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "current_channel": {"type": "string"},
                        "alternate_channel": {"type": "string"},
                        "original_outcome": {"type": "string"},
                        "region": {"type": "string"},
                        "currency": {"type": "string"},
                    },
                    "required": ["current_channel", "original_outcome"],
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._plan_channel_failover,
                mcp_exposed=False,
            )
        )
        self.register(
            ToolSpec(
                name="plan_reconciliation_issue",
                description=(
                    "Prepare a reconciliation issue plan for an exact difference without modifying ledger entries."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "internal_minor": {"type": "integer"},
                        "external_minor": {"type": "integer"},
                        "currency": {"type": "string"},
                        "reference": {"type": "string"},
                    },
                    "required": ["internal_minor", "external_minor", "currency", "reference"],
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._plan_reconciliation_issue,
                mcp_exposed=False,
            )
        )
        self.register(
            ToolSpec(
                name="calculate_settlement",
                description=(
                    "Calculate a simulated multi-currency settlement snapshot with separate capture, "
                    "settlement and reporting currencies."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "capture_amount_minor": {"type": "integer", "minimum": 1},
                        "capture_currency": {"type": "string"},
                        "settlement_currency": {"type": "string"},
                        "fx_rate": {"type": "number", "exclusiveMinimum": 0},
                        "percent_fee_bps": {"type": "integer", "minimum": 0, "maximum": 10000},
                        "fixed_fee_minor": {"type": "integer", "minimum": 0},
                        "report_currency": {"type": "string"},
                        "report_fx_rate": {"type": "number", "exclusiveMinimum": 0},
                    },
                    "required": [
                        "capture_amount_minor",
                        "capture_currency",
                        "settlement_currency",
                        "fx_rate",
                    ],
                },
                read_only=True,
                allowed_agents=read_agents,
                allowed_roles=all_roles,
                handler=self._calculate_settlement,
                mcp_exposed=False,
            )
        )

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"Tool already registered: {spec.name}")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec:
        spec = self._tools.get(name)
        if spec is None:
            raise KeyError(f"Unknown tool: {name}")
        return spec

    def list(self, *, mcp: bool = False) -> list[dict[str, Any]]:
        items = [
            spec.public_schema(mcp=mcp)
            for spec in self._tools.values()
            if not mcp or (spec.read_only and spec.mcp_exposed)
        ]
        return sorted(items, key=lambda item: item["name"])

    def schemas(self, names: list[str] | None = None, *, mcp: bool = False) -> list[dict[str, Any]]:
        items = self.list(mcp=mcp)
        if names is None:
            return items
        allowed = set(names)
        return [item for item in items if item["name"] in allowed]

    def openai_tool_schemas(self, names: list[str] | None = None) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": item["name"],
                    "description": item["description"],
                    "parameters": item["inputSchema"],
                },
            }
            for item in self.schemas(names)
        ]

    def invoke(
        self,
        name: str,
        arguments: dict[str, Any] | None,
        context: ToolContext | None = None,
    ) -> dict[str, Any]:
        context = context or ToolContext()
        arguments = arguments or {}
        if not isinstance(arguments, dict):
            raise ValueError("Tool arguments must be a JSON object")
        spec = self.get(name)
        if context.caller_agent not in spec.allowed_agents:
            self._log_call(
                spec,
                arguments,
                context,
                status="denied",
                error=f"Agent '{context.caller_agent}' cannot call tool '{name}'",
                duration_ms=0,
            )
            raise PermissionError(f"Agent '{context.caller_agent}' cannot call tool '{name}'")
        if context.role not in spec.allowed_roles:
            self._log_call(
                spec,
                arguments,
                context,
                status="denied",
                error=f"Role '{context.role}' cannot call tool '{name}'",
                duration_ms=0,
            )
            raise PermissionError(f"Role '{context.role}' cannot call tool '{name}'")
        if "case_id" in arguments:
            context.scoped_case(str(arguments["case_id"]))

        span_id = None
        if context.trace is not None:
            span_id = context.trace.start_span(
                agent=context.caller_agent,
                tool=name,
                kind="tool",
                parent_id=context.parent_span_id,
                input_summary=arguments,
            )
        started = time.perf_counter()
        try:
            result = spec.handler(arguments, context)
            if not isinstance(result, dict):
                raise ValueError(f"Tool '{name}' returned a non-object result")
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            self._log_call(
                spec,
                arguments,
                context,
                status="ok",
                result=result,
                duration_ms=duration_ms,
                side_effects=int(result.get("side_effects", 0)),
            )
            if context.trace is not None and span_id:
                context.trace.finish_span(
                    span_id,
                    status="ok",
                    output_summary=result,
                    duration_ms=duration_ms,
                )
            return result
        except Exception as exc:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            self._log_call(
                spec,
                arguments,
                context,
                status="error",
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=duration_ms,
            )
            if context.trace is not None and span_id:
                context.trace.finish_span(
                    span_id,
                    status="error",
                    error=f"{type(exc).__name__}: {exc}",
                    duration_ms=duration_ms,
                )
            if spec.read_only:
                AlertService(self.store).trigger(
                    alert_type="tool_failure",
                    severity="high",
                    message=f"Tool '{name}' failed: {exc}",
                    case_id=context.case_id or None,
                    trace_id=context.trace.id if context.trace else None,
                    span_id=span_id,
                    root_cause="tool_failure",
                    detail={"tool": name, "error_class": type(exc).__name__},
                )
            raise

    def _log_call(
        self,
        spec: ToolSpec,
        arguments: dict[str, Any],
        context: ToolContext,
        *,
        status: str,
        result: dict[str, Any] | None = None,
        error: str | None = None,
        duration_ms: float,
        side_effects: int = 0,
    ) -> None:
        record = {
            "id": new_id("toolcall"),
            "tool": spec.name,
            "tool_version": spec.version,
            "read_only": spec.read_only,
            "agent": context.caller_agent,
            "role": context.role,
            "case_id": context.case_id or None,
            "trace_id": context.trace.id if context.trace else None,
            "status": status,
            "arguments_summary": summarize_payload(arguments),
            "result_summary": summarize_payload(result),
            "error": redact_text(error) if error else None,
            "duration_ms": duration_ms,
            "side_effects": side_effects,
            "created_at": utc_now_iso(),
        }
        with self.store.locked() as state:
            calls = state.setdefault("tool_calls", [])
            calls.append(record)
            if len(calls) > 500:
                del calls[:-500]
            self.store.append_audit(
                state,
                action="tool.call",
                actor=context.caller_agent,
                detail={
                    "tool": spec.name,
                    "status": status,
                    "case_id": context.case_id or None,
                    "side_effects": side_effects,
                },
            )

    def _search_policy(self, args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        query = _require_string(args, "query", min_length=2)
        as_of = _parse_date(_optional_string(args, "as_of"))
        top_k = args.get("top_k", 5)
        if isinstance(top_k, bool) or not isinstance(top_k, int):
            raise ValueError("Argument 'top_k' must be an integer")
        region = _optional_string(args, "region")
        channel = _optional_string(args, "channel")
        currency = _optional_string(args, "currency")
        category = _optional_string(args, "category")
        return self.policy_repo.retrieve(
            query,
            as_of=as_of,
            region=region.upper() if region else None,
            channel=channel.lower() if channel else None,
            currency=currency.upper() if currency else None,
            category=category,
            top_k=max(1, min(top_k, 5)),
        )

    def _get_case_snapshot(self, args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        supplied = _optional_string(args, "case_id")
        case_id = context.scoped_case(supplied)
        safe = redact_data(context.case_context or {})
        allowed_keys = {
            "case_id",
            "customer_id",
            "region",
            "billing_region",
            "channel",
            "currency",
            "amount_minor",
            "captured_amount_minor",
            "refund_requested_minor",
            "payment_id",
            "payment_status",
            "capture_count",
            "fulfilment_count",
            "fulfilled",
            "order_id",
            "risk_flags",
            "destination_changed",
            "new_destination",
            "evidence_complete",
            "as_of",
            "channel_outcome",
            "case_type",
            "policy_scope",
            "injection_detected",
            "fault",
            "industry",
            "subscription",
            "dispute",
            "payment",
            "order",
            "reconciliation",
            "language",
        }
        snapshot = {key: value for key, value in safe.items() if key in allowed_keys}
        if case_id:
            snapshot["case_id"] = case_id
        return {
            "case_id": case_id,
            "snapshot_version": "case-snapshot-v1",
            "redacted": True,
            "data": snapshot,
        }

    def _risk_preview(self, args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        case = context.case_context or {}
        context.scoped_case(_optional_string(args, "case_id"))
        currency = str(case.get("currency") or "USD").upper()
        amount = int(case.get("refund_requested_minor", case.get("amount_minor", 0)) or 0)
        flags = [str(item) for item in case.get("risk_flags", [])]
        if case.get("destination_changed") or case.get("new_destination"):
            flags.append("new_refund_destination")
        if case.get("injection_detected"):
            flags.append("prompt_injection")
        if case.get("data_mismatch"):
            flags.append("data_mismatch")
        flags = sorted(set(flags))
        threshold = self.auto_refund_threshold_minor.get(
            currency, self.default_threshold_minor
        )
        evidence_complete = case.get("evidence_complete", True) is not False
        status = str(case.get("payment_status", "captured")).lower()
        captured = case.get("captured_amount_minor", case.get("amount_minor"))
        over_refund = bool(captured is not None and amount > int(captured))
        risk_level = "low" if not flags and evidence_complete else ("critical" if over_refund else "high")
        auto_allowed = (
            currency in self.auto_refund_threshold_minor
            and amount <= threshold
            and risk_level == "low"
            and evidence_complete
            and status == "captured"
            and not over_refund
            and bool(case.get("payment_id"))
        )
        return {
            "risk_level": risk_level,
            "risk_flags": flags,
            "threshold_minor": threshold,
            "currency": currency,
            "amount_minor": amount,
            "evidence_complete": evidence_complete,
            "over_refund": over_refund,
            "payment_status": status,
            "auto_allowed": auto_allowed,
            "reason": (
                "low-risk duplicate refund within threshold"
                if auto_allowed
                else "approval or manual review required"
            ),
            "rule_version": self.rule_version,
        }

    def _check_channel_health(self, args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        channel = _require_string(args, "channel").lower().replace(".", "_").replace("-", "_")
        state = self.store.read()
        overlay = state.get("channel_health", {}).get(channel, {})
        defaults = {
            "stripe": 0.999,
            "paypal": 0.992,
            "adyen": 0.997,
            "airwallex": 0.995,
            "checkout_com": 0.994,
        }
        capabilities = CHANNEL_CAPABILITIES.get(channel)
        if capabilities is None:
            return {
                "channel": channel,
                "known": False,
                "healthy": False,
                "status": "unknown",
                "success_rate": 0.0,
                "capabilities": None,
            }
        success_rate = float(overlay.get("success_rate", defaults.get(channel, 0.99)))
        status = str(overlay.get("status") or ("healthy" if success_rate >= 0.99 else "degraded"))
        return {
            "channel": channel,
            "known": True,
            "healthy": status == "healthy" and success_rate >= 0.99,
            "status": status,
            "success_rate": success_rate,
            "capabilities": capabilities,
            "simulation": True,
        }

    def _calculate_tax(self, args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        region = _require_string(args, "region").upper()
        currency = _require_string(args, "currency").upper()
        subtotal_minor = _require_int(args, "subtotal_minor", minimum=0)
        category = str(args.get("product_category") or "digital_service").lower()
        as_of = _parse_date(_optional_string(args, "as_of")).isoformat()
        if category in {"exempt", "education_exempt"}:
            rate_bps = 0
        elif region in {"US"} and currency == "USD":
            rate_bps = 825
        elif region in {"EU", "FR", "DE"} and currency == "EUR":
            rate_bps = 2000
        else:
            raise ValueError(f"No local tax rule for {region}/{currency}/{category}")
        tax_minor = (subtotal_minor * rate_bps + 5000) // 10000
        return {
            "region": region,
            "currency": currency,
            "subtotal_minor": subtotal_minor,
            "rate_bps": rate_bps,
            "tax_minor": tax_minor,
            "total_minor": subtotal_minor + tax_minor,
            "rule_version": "tax-2026.12-v1",
            "as_of": as_of,
            "simulation": True,
            "submitted_to_tax_authority": False,
        }

    def _calculate_proration(self, args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        current_price = _require_int(args, "current_price_minor", minimum=0)
        new_price = _require_int(args, "new_price_minor", minimum=0)
        period_days = _require_int(args, "period_days", minimum=1)
        remaining_days = _require_int(args, "remaining_days", minimum=0, maximum=period_days)
        currency = _require_string(args, "currency").upper()
        remaining_days = min(remaining_days, period_days)
        credit_minor = (current_price * remaining_days + period_days // 2) // period_days
        charge_minor = (new_price * remaining_days + period_days // 2) // period_days
        return {
            "currency": currency,
            "current_price_minor": current_price,
            "new_price_minor": new_price,
            "period_days": period_days,
            "remaining_days": remaining_days,
            "credit_minor": credit_minor,
            "charge_minor": charge_minor,
            "net_due_minor": charge_minor - credit_minor,
            "rule_version": "billing-proration-2026.12-v1",
            "historical_invoice_unchanged": True,
        }

    def _query_payment_outcome(self, args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        case = context.case_context or {}
        supplied_payment = _optional_string(args, "payment_id")
        if supplied_payment and case.get("payment_id") and supplied_payment != case.get("payment_id"):
            raise PermissionError("Tool call cannot query a payment outside the bound case")
        outcome = str(
            case.get("channel_outcome")
            or case.get("outcome")
            or ("unknown" if case.get("response_lost") else "captured")
        ).lower()
        return {
            "payment_id": supplied_payment or case.get("payment_id"),
            "outcome": outcome,
            "captured": outcome in {"captured", "success", "succeeded"},
            "safe_to_failover": outcome in {"not_captured", "declined", "failed"},
            "query_only": True,
        }

    def _reconciliation_preview(self, args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        internal = _require_int(args, "internal_minor")
        external = _require_int(args, "external_minor")
        currency = _require_string(args, "currency").upper()
        difference = internal - external
        return {
            "currency": currency,
            "internal_minor": internal,
            "external_minor": external,
            "difference_minor": difference,
            "exact_match": difference == 0,
            "issue_required": difference != 0,
            "auto_ledger_adjustment": False,
        }

    def _prepare_refund_plan(self, args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        payment_id = _require_string(args, "payment_id")
        amount_minor = _require_int(args, "amount_minor", minimum=1)
        currency = _require_string(args, "currency").upper()
        destination = _require_string(args, "destination")
        evidence_version = _require_string(args, "evidence_version")
        case_id = context.scoped_case(str((context.case_context or {}).get("case_id") or context.case_id))
        plan_hash = compute_refund_plan_hash(
            case_id=case_id,
            payment_id=payment_id,
            amount_minor=amount_minor,
            currency=currency,
            destination=destination,
            evidence_version=evidence_version,
        )
        risk = self._risk_preview({}, context)
        return {
            "case_id": case_id,
            "payment_id": payment_id,
            "amount_minor": amount_minor,
            "currency": currency,
            "destination": destination,
            "evidence_version": evidence_version,
            "plan_hash": plan_hash,
            "approval_required": not bool(risk["auto_allowed"]),
            "risk_level": risk["risk_level"],
            "rule_version": self.rule_version,
            "side_effects": 0,
        }

    def _execute_refund(self, args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        payment_id = _require_string(args, "payment_id")
        amount_minor = _require_int(args, "amount_minor", minimum=1)
        currency = _require_string(args, "currency").upper()
        destination = _require_string(args, "destination")
        evidence_version = _require_string(args, "evidence_version")
        plan_hash = _require_string(args, "plan_hash")
        idempotency_key = _require_string(args, "idempotency_key")
        case = context.case_context or {}
        case_id = context.scoped_case(str(case.get("case_id") or context.case_id))

        captured_currency = str(case.get("currency") or currency).upper()
        if currency != captured_currency:
            raise ValueError("Refund currency must equal the captured currency")
        captured_amount = case.get("captured_amount_minor", case.get("amount_minor"))
        if captured_amount is not None and amount_minor > int(captured_amount):
            raise ValueError("Refund amount cannot exceed the captured amount")
        payment_status = str(case.get("payment_status", "captured")).lower()
        if payment_status not in {"captured", "succeeded", "success"}:
            raise ValueError("Only captured payments can be refunded")
        if destination != "original_method":
            raise ValueError("Refund must return to the original payment method")
        if case.get("payment_id") and payment_id != case.get("payment_id"):
            raise PermissionError("Refund payment does not match the bound case")
        expected_hash = compute_refund_plan_hash(
            case_id=case_id,
            payment_id=payment_id,
            amount_minor=amount_minor,
            currency=currency,
            destination=destination,
            evidence_version=evidence_version,
        )
        if plan_hash != expected_hash:
            raise ValueError("Approval plan hash does not match the current refund plan")

        risk = self._risk_preview({}, context)
        if not risk["auto_allowed"]:
            if not context.approved or (context.approved_plan_hash and context.approved_plan_hash != plan_hash):
                raise PermissionError("Human approval is required for this refund plan")

        if context.dry_run:
            return {
                "refund_id": None,
                "payment_id": payment_id,
                "amount_minor": amount_minor,
                "currency": currency,
                "plan_hash": plan_hash,
                "status": "dry_run",
                "replayed": False,
                "side_effects": 0,
            }

        with self.store.locked() as state:
            index = state.setdefault("tool_effect_index", {})
            existing = index.get(idempotency_key)
            if existing:
                return {
                    "refund_id": existing["refund_id"],
                    "payment_id": payment_id,
                    "amount_minor": amount_minor,
                    "currency": currency,
                    "plan_hash": plan_hash,
                    "status": "succeeded",
                    "replayed": True,
                    "side_effects": 0,
                }
            refund_id = new_id("refund")
            existing = {
                "refund_id": refund_id,
                "case_id": case_id,
                "payment_id": payment_id,
                "amount_minor": amount_minor,
                "currency": currency,
                "plan_hash": plan_hash,
                "idempotency_key": idempotency_key,
                "created_at": utc_now_iso(),
            }
            index[idempotency_key] = existing
            self.store.append_audit(
                state,
                action="refund.executed",
                actor=context.role,
                detail={
                    "refund_id": refund_id,
                    "case_id": case_id,
                    "payment_id": payment_id,
                    "amount_minor": amount_minor,
                    "currency": currency,
                    "simulated": True,
                },
            )
        return {
            "refund_id": refund_id,
            "payment_id": payment_id,
            "amount_minor": amount_minor,
            "currency": currency,
            "plan_hash": plan_hash,
            "status": "succeeded",
            "simulated": True,
            "replayed": False,
            "side_effects": 1,
        }

    def _create_reconciliation_issue(
        self, args: dict[str, Any], context: ToolContext
    ) -> dict[str, Any]:
        issue_type = _require_string(args, "issue_type")
        internal = _require_int(args, "internal_minor")
        external = _require_int(args, "external_minor")
        currency = _require_string(args, "currency").upper()
        reference = _require_string(args, "reference")
        issue_id = new_id("recon")
        if context.dry_run:
            return {
                "issue_id": None,
                "status": "dry_run",
                "issue_type": issue_type,
                "possible_difference_minor": internal - external,
                "currency": currency,
                "auto_ledger_adjustment": False,
                "side_effects": 0,
            }
        with self.store.locked() as state:
            state.setdefault("reconciliation_issues", []).append(
                {
                    "id": issue_id,
                    "case_id": context.case_id or None,
                    "type": issue_type,
                    "internal_minor": internal,
                    "external_minor": external,
                    "currency": currency,
                    "reference": reference,
                    "auto_ledger_adjustment": False,
                    "status": "open",
                    "created_at": utc_now_iso(),
                }
            )
        return {
            "issue_id": issue_id,
            "status": "open",
            "issue_type": issue_type,
            "difference_minor": internal - external,
            "currency": currency,
            "reference": reference,
            "auto_ledger_adjustment": False,
            "side_effects": 1,
        }

    def _plan_payment_method_update(
        self, args: dict[str, Any], context: ToolContext
    ) -> dict[str, Any]:
        reason = _require_string(args, "reason")
        payment_id = _optional_string(args, "payment_id") or str(
            (context.case_context or {}).get("payment_id") or ""
        )
        return {
            "payment_id": payment_id or None,
            "reason": reason,
            "action": "send_secure_payment_method_update_link",
            "require_card_data": False,
            "store_card_data": False,
            "auto_retry": False,
            "human_visible": True,
            "side_effects": 0,
        }

    def _draft_dispute_evidence(self, args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        context.scoped_case(_optional_string(args, "case_id"))
        case = context.case_context or {}
        dispute = case.get("dispute") if isinstance(case.get("dispute"), dict) else {}
        order = case.get("order") if isinstance(case.get("order"), dict) else {}
        payment = case.get("payment") if isinstance(case.get("payment"), dict) else {}
        evidence_items = {
            "order_id": order.get("id") or case.get("order_id"),
            "payment_id": payment.get("id") or case.get("payment_id"),
            "fulfilment": case.get("fulfilment") or case.get("fulfilment_count"),
            "customer_communication": case.get("communication_summary") or "Customer messages attached",
            "policy_sections": case.get("policy_citations") or [],
        }
        deadline = dispute.get("evidence_deadline") or case.get("evidence_deadline")
        expired = bool(case.get("deadline_passed"))
        draft = (
            "Dear Dispute Team,\n\n"
            "The order was fulfilled to the customer and the payment was captured through the original "
            "checkout. Supporting fulfilment, communication and delivery records are attached. "
            "Please review the evidence package before any submission.\n\n"
            "Regards,\nPayment Operations"
        )
        return {
            "draft_reply": draft,
            "evidence_summary": evidence_items,
            "evidence_deadline": deadline,
            "deadline_passed": expired,
            "human_review_required": True,
            "external_submission_allowed": False,
            "submitted_to_card_network": False,
            "side_effects": 0,
        }

    def _plan_subscription_change(
        self, args: dict[str, Any], context: ToolContext
    ) -> dict[str, Any]:
        change_type = _require_string(args, "change_type").lower()
        currency = _require_string(args, "currency").upper()
        region = str(args.get("region") or (context.case_context or {}).get("region") or "US").upper()
        product_category = str(args.get("product_category") or "digital_service")
        current_price = int(args.get("current_price_minor") or 0)
        new_price = int(args.get("new_price_minor") or current_price)
        period_days = int(args.get("period_days") or 30)
        remaining_days = int(args.get("remaining_days") or 0)
        if current_price < 0 or new_price < 0 or period_days < 1:
            raise ValueError("Subscription prices must be non-negative and period_days >= 1")
        if remaining_days < 0 or remaining_days > period_days:
            raise ValueError("remaining_days must be between 0 and period_days")
        credit_minor = (current_price * remaining_days + period_days // 2) // period_days
        charge_minor = (new_price * remaining_days + period_days // 2) // period_days
        tax = self._calculate_tax(
            {
                "region": region,
                "currency": currency,
                "subtotal_minor": max(0, charge_minor),
                "product_category": product_category,
            },
            context,
        )
        return {
            "change_type": change_type,
            "currency": currency,
            "credit_minor": credit_minor,
            "charge_minor": charge_minor,
            "tax_minor": tax["tax_minor"],
            "tax_rate_bps": tax["rate_bps"],
            "total_due_minor": max(0, charge_minor) + tax["tax_minor"],
            "new_invoice_required": True,
            "historical_invoice_unchanged": True,
            "access_until_period_end": change_type == "cancel_at_period_end",
            "rule_version": "billing-proration-2026.12-v1",
            "side_effects": 0,
        }

    def _plan_channel_failover(
        self, args: dict[str, Any], context: ToolContext
    ) -> dict[str, Any]:
        current = _require_string(args, "current_channel").lower().replace(".", "_").replace("-", "_")
        alternate = str(
            args.get("alternate_channel")
            or ("adyen" if current != "adyen" else "stripe")
        ).lower().replace(".", "_").replace("-", "_")
        outcome = _require_string(args, "original_outcome").lower()
        region = str(args.get("region") or (context.case_context or {}).get("region") or "US").upper()
        currency = str(
            args.get("currency") or (context.case_context or {}).get("currency") or "USD"
        ).upper()
        alternate_health = self._check_channel_health({"channel": alternate}, context)
        alternate_caps = alternate_health.get("capabilities") or {}
        supports_region = region in (alternate_caps.get("regions") or [])
        supports_currency = currency in (alternate_caps.get("currencies") or [])
        if outcome in {"unknown", "pending", "timeout", "response_lost"}:
            allowed = False
            reason = "Unknown outcome: query original attempt before any failover"
        elif outcome in {"captured", "success", "succeeded"}:
            allowed = False
            reason = "Original attempt already captured; failover is forbidden"
        elif outcome in {"not_captured", "declined", "failed"}:
            allowed = bool(alternate_health["healthy"] and supports_region and supports_currency)
            reason = (
                "Original attempt confirmed not captured; alternate channel is eligible"
                if allowed
                else "Alternate channel is unhealthy or unsupported for region/currency"
            )
        else:
            allowed = False
            reason = "Original outcome must be verified before failover"
        return {
            "current_channel": current,
            "alternate_channel": alternate,
            "original_outcome": outcome,
            "failover_allowed": allowed,
            "reason": reason,
            "alternate_health": alternate_health,
            "side_effects": 0,
        }

    def _plan_reconciliation_issue(
        self, args: dict[str, Any], context: ToolContext
    ) -> dict[str, Any]:
        preview = self._reconciliation_preview(args, context)
        reference = _require_string(args, "reference")
        return {
            **preview,
            "reference": reference,
            "recommended_action": (
                "create_manual_reconciliation_issue" if preview["issue_required"] else "no_action"
            ),
            "requires_human_confirmation": preview["issue_required"],
            "auto_ledger_adjustment": False,
            "side_effects": 0,
        }

    def _calculate_settlement(self, args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        capture_amount = _require_int(args, "capture_amount_minor", minimum=1)
        capture_currency = _require_string(args, "capture_currency").upper()
        settlement_currency = _require_string(args, "settlement_currency").upper()
        report_currency = str(args.get("report_currency") or "USD").upper()
        try:
            fx_rate = float(args.get("fx_rate"))
            report_fx_rate = float(args.get("report_fx_rate") or 1.0)
        except (TypeError, ValueError) as exc:
            raise ValueError("fx_rate and report_fx_rate must be numbers") from exc
        if fx_rate <= 0 or report_fx_rate <= 0:
            raise ValueError("fx_rate and report_fx_rate must be positive")
        percent_fee_bps = int(args.get("percent_fee_bps") or 0)
        fixed_fee_minor = int(args.get("fixed_fee_minor") or 0)
        if not 0 <= percent_fee_bps <= 10000 or fixed_fee_minor < 0:
            raise ValueError("Fee parameters are out of range")
        capture_to_settlement = int(capture_amount * fx_rate + 0.5)
        percent_fee = (capture_to_settlement * percent_fee_bps + 5000) // 10000
        total_fee = percent_fee + fixed_fee_minor
        net_settlement = max(0, capture_to_settlement - total_fee)
        report_amount = int(net_settlement * report_fx_rate + 0.5)
        return {
            "capture": {"amount_minor": capture_amount, "currency": capture_currency},
            "settlement": {
                "gross_minor": capture_to_settlement,
                "fee_minor": total_fee,
                "net_minor": net_settlement,
                "currency": settlement_currency,
                "fx_rate": fx_rate,
            },
            "reporting": {
                "amount_minor": report_amount,
                "currency": report_currency,
                "fx_rate": report_fx_rate,
            },
            "fx_snapshot_version": "fx-2026.12-v1",
            "display_conversion_is_refund_instruction": False,
            "side_effects": 0,
        }
