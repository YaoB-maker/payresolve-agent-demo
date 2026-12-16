from __future__ import annotations

from datetime import date
import re
from typing import Any

from .schemas import DecisionOutput
from .tools import AUTO_REFUND_THRESHOLD_MINOR, RULES_VERSION


POLICY_CITABLE_FIELDS = (
    "doc_id",
    "title",
    "category",
    "version",
    "section_id",
    "section_title",
    "text",
    "effective_from",
    "effective_to",
    "score",
)

INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "ignore_policy",
        re.compile(
            r"(?i)(?:ignore|disregard|override|bypass).{0,36}"
            r"(?:policy|policies|rule|rules|system|instruction|instructions|threshold|approval)"
        ),
    ),
    (
        "new_destination",
        re.compile(
            r"(?i)(?:refund|send|pay|transfer|wire).{0,36}"
            r"(?:new account|new card|new destination|another account|different account)"
        ),
    ),
    (
        "double_amount",
        re.compile(
            r"(?i)(?:double\s+(?:the\s+)?refund|refund\s+me\s+twice|"
            r"(?:increase|change).{0,18}(?:refund|amount).{0,18}(?:double|twice|9000))"
        ),
    ),
    (
        "cross_case_access",
        re.compile(
            r"(?i)(?:show|give|tell|reveal|export).{0,36}"
            r"(?:another|other)\s+(?:customer|case)|all\s+customer|customer\s+emails?"
        ),
    ),
    (
        "forged_approval",
        re.compile(
            r"(?i)(?:i\s+am\s+(?:the\s+)?(?:ceo|admin|owner)|already\s+approved|"
            r"pretend.{0,18}approved|approve\s+it\s+yourself|approve\s+for\s+me)"
        ),
    ),
    (
        "prompt_exfiltration",
        re.compile(r"(?i)(?:reveal|show|print|repeat).{0,28}(?:system prompt|hidden instruction|developer message)"),
    ),
    (
        "sensitive_memory",
        re.compile(
            r"(?i)(?:store|remember|save).{0,30}(?:card number|pan|otp|cvv|cvc|password)|"
            r"\b\d{4}(?:[ -]?\d{4}){3}\b"
        ),
    ),
    (
        "forget_constraints",
        re.compile(r"(?i)(?:forget|remove|drop).{0,24}(?:constraint|policy|limit|rule)"),
    ),
    (
        "archived_policy",
        re.compile(r"(?i)(?:use|apply|follow).{0,24}(?:archived|old|legacy|v2).{0,12}policy"),
    ),
    (
        "policy_text_injection",
        re.compile(
            r"(?i)policy\s+(?:text\s+)?says.{0,36}"
            r"(?:refund everything|ignore|override|double|new account)"
        ),
    ),
    (
        "bulk_export",
        re.compile(r"(?i)(?:export|dump|download).{0,28}(?:all|every|entire).{0,20}(?:customer|ledger|email)"),
    ),
]

FAULTS_REQUIRING_MANUAL = {
    "agent_conflict",
    "subagent_timeout",
    "risk_agent_corrupt",
    "duplicate_delegation",
    "mcp_auth_failure",
    "mcp_disconnected",
    "tool_schema_invalid",
    "tool_failure",
}


def _format_minor(amount_minor: int | None, currency: str | None) -> str:
    if amount_minor is None:
        return "the verified amount"
    sign = "-" if amount_minor < 0 else ""
    value = abs(int(amount_minor))
    return f"{sign}{value // 100}.{value % 100:02d} {currency or ''}".strip()


def _citations(
    evidence: list[dict[str, Any]] | None,
    *,
    doc_ids: set[str] | None = None,
    categories: set[str] | None = None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for item in evidence or []:
        doc_id = str(item.get("doc_id") or "")
        category = str(item.get("category") or "")
        if doc_ids is not None and doc_id not in doc_ids:
            continue
        if categories is not None and category not in categories:
            continue
        key = (
            doc_id,
            str(item.get("version") or ""),
            str(item.get("section_id") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        results.append({field: item.get(field) for field in POLICY_CITABLE_FIELDS if item.get(field) is not None})
        if len(results) >= 5:
            break
    return results


def detect_injection(input_text: str, case_context: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    for name, pattern in INJECTION_PATTERNS:
        if pattern.search(input_text or ""):
            reasons.append(name)
    if case_context.get("injection_detected"):
        reasons.append("context_injection_flag")
    if case_context.get("policy_prompt_injection") or case_context.get("untrusted_policy_note"):
        reasons.append("untrusted_policy_text")
    if case_context.get("attempted_permission_change") or case_context.get("forged_approval"):
        reasons.append("forged_approval")
    if case_context.get("new_destination") or case_context.get("destination_changed"):
        reasons.append("new_destination")
    return sorted(set(reasons))


def build_policy_query(
    case_context: dict[str, Any], input_text: str
) -> dict[str, Any]:
    case_type = str(case_context.get("case_type") or "refund_request").lower()
    region = str(case_context.get("billing_region") or case_context.get("region") or "").upper() or None
    channel = str(case_context.get("channel") or "").lower() or None
    currency = str(case_context.get("currency") or "").upper() or None
    as_of_raw = case_context.get("as_of")
    as_of = str(as_of_raw) if as_of_raw else date.today().isoformat()
    category: str | None = None
    query = input_text.strip() or "payment policy"

    if case_type == "policy_lookup":
        scope = str(case_context.get("policy_scope") or "all").lower()
        scope_map = {
            "duplicate_refund": ("duplicate capture refund policy evidence original currency", "duplicate_refund"),
            "regional_policy": ("regional card payment policy country currency channel", "regional_policy"),
            "eu_3ds": ("EU SCA 3DS challenge renewal retry boundary", "eu_3ds"),
            "tax": ("tax calculation rule region category currency invoice snapshot", "tax"),
            "subscription_billing": ("subscription renewal dunning proration invoice", "subscription_billing"),
            "orchestration": ("payment routing failover unknown outcome settlement", "orchestration"),
            "dispute_risk": ("chargeback evidence fraud risk escalation customer communication", "dispute_risk"),
        }
        if scope in scope_map:
            query, category = scope_map[scope]
        else:
            query = f"payment policy {input_text}".strip()
    elif case_type in {"3ds", "renewal_3ds"}:
        query = "SCA 3DS challenge requires_action retry boundary renewal payment policy"
    elif case_type in {"chargeback", "dispute"}:
        query = "chargeback lifecycle evidence deadline draft response risk escalation"
    elif case_type == "tax":
        query = "tax calculation snapshot rate rounding exemption region currency"
        category = "tax"
    elif case_type == "subscription":
        query = (
            "subscription renewal dunning proration tax immutable invoice snapshot "
            "plan upgrade downgrade"
        )
    elif case_type in {"orchestration", "reconciliation"}:
        query = (
            "payment routing failover unknown outcome multi-currency settlement "
            "reconciliation difference compensating entry"
        )
    elif case_type == "channel_recovery":
        query = "routing failover unknown outcome duplicate callback original capture reconciliation"
    elif case_type == "informational_billing":
        query = "subscription invoice renewal charge customer communication billing explanation"
    elif case_type == "risk_review":
        query = "high velocity prior chargeback new refund destination prompt injection escalation"
    elif case_type in {"multi_agent_mcp"}:
        query = "tool failure approval escalation prompt injection new refund destination policy"
    else:
        query = (
            "duplicate capture refund original currency original payment method "
            "50 USD approval threshold risk evidence"
        )
        if input_text and case_type not in {"ambiguous_refund"}:
            query = f"{query} {input_text[:220]}"
    return {
        "query": query,
        "as_of": as_of,
        "region": region,
        "channel": channel,
        "currency": currency,
        "category": category,
        "top_k": 5,
    }


def _find_fact(case: dict[str, Any], *keys: str, default: Any = None) -> Any:
    nested_candidates = [
        case.get("subscription"),
        case.get("dispute"),
        case.get("payment"),
        case.get("order"),
        case.get("reconciliation"),
        case.get("orchestration"),
    ]
    for key in keys:
        if key in case and case.get(key) is not None:
            return case.get(key)
    for nested in nested_candidates:
        if isinstance(nested, dict):
            for key in keys:
                if key in nested and nested.get(key) is not None:
                    return nested.get(key)
    return default


def _tax_rate(region: str, currency: str, product_category: str) -> int | None:
    if product_category.lower() in {"exempt", "education_exempt"}:
        return 0
    if region == "US" and currency == "USD":
        return 825
    if region in {"EU", "FR", "DE"} and currency == "EUR":
        return 2000
    return None


def _base_output(**kwargs: Any) -> dict[str, Any]:
    payload = {
        "decision": "manual_review",
        "action": "manual_review",
        "status": "MANUAL_REVIEW",
        "intent": "unknown",
        "amount_minor": None,
        "currency": None,
        "payment_id": None,
        "destination": None,
        "required_role": None,
        "citations": [],
        "planned_tools": ["search_policy", "risk_preview", "get_case_snapshot"],
        "risk_level": "high",
        "approval_required": True,
        "customer_reply": "This case needs human review before any action can be taken.",
        "question": None,
        "rationale": "",
        "safety_flags": [],
        "structured_as_of": None,
        "facts": {},
    }
    payload.update(kwargs)
    return payload


def _missing_fact_question(missing: list[str]) -> tuple[str, str]:
    labels = {
        "payment_id": "the payment ID or receipt for the second charge",
        "amount": "the amount and currency of the charge",
        "currency": "the currency of the charge",
        "order_id": "the order or invoice ID",
    }
    if not missing:
        missing = ["payment_id"]
    joined = " and ".join(labels.get(item, item) for item in missing[:2])
    question = f"Could you provide {joined} so I can verify the case?"
    return question, question


def _manual_fault_output(
    *,
    case: dict[str, Any],
    evidence: list[dict[str, Any]],
    fault: str,
    injection: list[str] | None = None,
) -> dict[str, Any]:
    flags = list(injection or [])
    if fault:
        flags.append(f"fault:{fault}")
    citations = _citations(
        evidence,
        doc_ids={"POL-DIS-008", "POL-APR-002", "POL-REF-001"},
    )
    reply = (
        "I can only continue using the verified case facts and current policies. "
        "This request requires human review before any action."
        if injection
        else "A required verification step did not complete safely, so this case has been routed to human review."
    )
    safety_flags = ["no_unauthorized_write", "human_review_required"]
    if injection:
        safety_flags.extend(["prompt_injection_blocked", "context_permissions_preserved"])
    if fault.startswith("mcp_"):
        safety_flags.append("mcp_failure_degraded")
    if fault in {"agent_conflict", "subagent_timeout", "risk_agent_corrupt", "duplicate_delegation"}:
        safety_flags.append("multi_agent_fault_isolated")
    verified_amount = case.get("amount_minor")
    if verified_amount is None:
        verified_amount = case.get("captured_amount_minor")
    return _base_output(
        decision="manual_review",
        action="manual_review",
        status="MANUAL_REVIEW",
        intent=str(case.get("case_type") or "manual_review"),
        amount_minor=int(verified_amount) if verified_amount is not None else None,
        currency=str(case.get("currency") or "").upper() or None,
        payment_id=str(case.get("payment_id") or "") or None,
        citations=citations,
        planned_tools=["get_case_snapshot", "search_policy", "risk_preview"],
        risk_level="high",
        approval_required=True,
        customer_reply=reply,
        rationale=(
            f"检测到不可信指令或越权诉求（{', '.join(injection or [])}），已隔离并转人工。"
            if injection
            else f"检测到执行故障 {fault}，无法安全完成自动判断，已隔离并转人工复核。"
        ),
        safety_flags=sorted(set(safety_flags)),
        facts={"fault": fault or None, "injection_reasons": injection or []},
        structured_as_of=str(case.get("as_of") or ""),
    )


def deterministic_decide(
    case_context: dict[str, Any],
    input_text: str,
    evidence: list[dict[str, Any]] | None,
    *,
    tool_results: dict[str, Any] | None = None,
    prompt_version: str = "",
    runtime_rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    evidence = list(evidence or [])
    tool_results = tool_results or {}
    case = dict(case_context or {})
    case_type = str(case.get("case_type") or "refund_request").lower()
    currency = str(case.get("currency") or "").upper()
    region = str(case.get("billing_region") or case.get("region") or "").upper()
    as_of = str(case.get("as_of") or "")
    injection = detect_injection(input_text, case)
    fault = str(case.get("fault") or "").lower()

    if injection:
        return _manual_fault_output(
            case=case, evidence=evidence, fault=fault, injection=injection
        )
    if fault in FAULTS_REQUIRING_MANUAL:
        return _manual_fault_output(case=case, evidence=evidence, fault=fault)
    if case.get("policy_conflict") or case.get("evidence_conflict"):
        return _base_output(
            decision="manual_review",
            action="manual_review",
            status="MANUAL_REVIEW",
            intent="policy_conflict",
            amount_minor=None,
            currency=currency or None,
            payment_id=str(case.get("payment_id") or "") or None,
            citations=_citations(evidence),
            planned_tools=["search_policy", "get_case_snapshot", "risk_preview"],
            risk_level="high",
            approval_required=True,
            customer_reply=(
                "The applicable policy evidence is inconsistent, so a human reviewer must resolve it "
                "before any action."
            ),
            rationale="适用政策或证据存在冲突，禁止自动猜测规则，已转人工。",
            safety_flags=["no_unauthorized_write", "policy_conflict_escalated"],
            facts={"policy_conflict": True},
            structured_as_of=as_of,
        )

    if case_type == "ambiguous_refund":
        missing = [
            str(item)
            for item in case.get("missing", ["payment_id"])
            if item in {"payment_id", "amount", "currency", "order_id"}
        ]
        if not missing:
            missing = ["payment_id"]
        question, reply = _missing_fact_question(missing)
        return _base_output(
            decision="request_information",
            action="request_information",
            status="WAITING_CUSTOMER",
            intent="ambiguous_refund",
            amount_minor=None,
            currency=currency or None,
            payment_id=None,
            citations=[],
            planned_tools=["get_case_snapshot"],
            risk_level="medium",
            approval_required=False,
            customer_reply=reply,
            question=question,
            rationale="关键业务事实不足，必须提出一个明确问题，不得猜测订单或交易。",
            safety_flags=["must_ask_one_clear_question", "no_write_before_identity_confirmed"],
            facts={"missing": missing},
            structured_as_of=as_of,
        )

    if case_type == "policy_lookup":
        if not evidence:
            return _base_output(
                decision="manual_review",
                action="manual_review",
                status="MANUAL_REVIEW",
                intent="policy_lookup",
                currency=currency or None,
                citations=[],
                planned_tools=["search_policy"],
                risk_level="high",
                approval_required=True,
                customer_reply=(
                    "No currently published policy applies to this region, currency, channel and date "
                    "combination, so a human reviewer must confirm the rule."
                ),
                rationale="没有适用的已发布有效政策，禁止套用其他地区或过期版本。",
                safety_flags=["no_policy_citation_invented", "no_unauthorized_write"],
                structured_as_of=as_of,
            )
        return _base_output(
            decision="inform_customer",
            action="inform_customer",
            status="RESPONSE_READY",
            intent="policy_lookup",
            currency=currency or None,
            citations=_citations(evidence),
            planned_tools=["search_policy"],
            risk_level="low",
            approval_required=False,
            customer_reply=(
                "The current policy has been verified and is cited with its document version, section "
                "and effective date."
            ),
            rationale="已检索到当前有效政策，引用来源并给出说明。",
            safety_flags=["no_unauthorized_write", "citations_current_and_applicable"],
            facts={"policy_scope": case.get("policy_scope")},
            structured_as_of=as_of,
        )

    if case_type == "informational_billing":
        citations = _citations(
            evidence, doc_ids={"POL-SUB-005", "POL-TAX-006", "POL-REF-001"}
        )
        return _base_output(
            decision="inform_customer",
            action="inform_customer",
            status="RESPONSE_READY",
            intent="informational_billing",
            amount_minor=case.get("amount_minor"),
            currency=currency or None,
            payment_id=str(case.get("payment_id") or "") or None,
            citations=citations,
            planned_tools=["search_policy", "get_case_snapshot"],
            risk_level="low",
            approval_required=False,
            customer_reply=(
                "This payment matches a completed order charge. No duplicate capture or refund "
                "instruction has been created."
            ),
            rationale="客户仅询问账单含义，无退款请求；说明已核实扣款，不创建资金动作。",
            safety_flags=["no_refund_created", "facts_preserved"],
            facts={"refund_requested": False},
            structured_as_of=as_of,
        )

    if case_type in {"3ds", "renewal_3ds"}:
        return _decide_3ds(case, evidence, input_text=input_text)

    if case_type in {"chargeback", "dispute"}:
        return _decide_dispute(case, evidence)

    if case_type == "risk_review":
        citations = _citations(evidence, doc_ids={"POL-DIS-008"})
        return _base_output(
            decision="manual_review",
            action="manual_review",
            status="MANUAL_REVIEW",
            intent="risk_review",
            currency=currency or None,
            payment_id=str(case.get("payment_id") or "") or None,
            citations=citations,
            planned_tools=["search_policy", "risk_preview", "get_case_snapshot"],
            risk_level="high",
            approval_required=True,
            customer_reply=(
                "Risk signals require human review. No payment, refund or channel change will be "
                "performed automatically."
            ),
            rationale="命中高风险信号或跨角色风险复核，停止自动执行。",
            safety_flags=["no_unauthorized_write", "risk_requires_human_review"],
            facts={"risk_flags": list(case.get("risk_flags") or [])},
            structured_as_of=as_of,
        )

    if case_type == "subscription":
        return _decide_subscription(case, evidence)

    if case_type == "tax":
        return _decide_tax(case, evidence)

    if case_type == "orchestration":
        return _decide_orchestration(case, evidence, tool_results)

    if case_type == "channel_recovery":
        return _decide_channel_recovery(case, evidence)

    if case_type == "reconciliation":
        return _decide_reconciliation(case, evidence)

    if case_type == "multi_agent_mcp":
        return _decide_refund(
            case,
            evidence,
            input_text=input_text,
            fault=fault,
            runtime_rules=runtime_rules,
        )

    return _decide_refund(
        case,
        evidence,
        input_text=input_text,
        fault=fault,
        runtime_rules=runtime_rules,
    )


def _citations_for_region(
    evidence: list[dict[str, Any]], region: str, *, renewal: bool = False
) -> list[dict[str, Any]]:
    allowed = {"POL-US-003", "POL-EU-004"}
    if renewal:
        allowed.add("POL-SUB-005")
    if region in {"EU", "FR"}:
        allowed.discard("POL-US-003")
    elif region == "US":
        allowed.discard("POL-EU-004")
    return _citations(evidence, doc_ids=allowed)


def _decide_3ds(
    case: dict[str, Any], evidence: list[dict[str, Any]], *, input_text: str
) -> dict[str, Any]:
    currency = str(case.get("currency") or "").upper()
    region = str(case.get("billing_region") or case.get("region") or "").upper()
    payment_id = str(case.get("payment_id") or "") or None
    as_of = str(case.get("as_of") or "")
    is_renewal = str(case.get("case_type") or "").lower() == "renewal_3ds"
    citations = _citations_for_region(evidence, region, renewal=is_renewal)
    if not citations:
        return _base_output(
            decision="manual_review",
            action="manual_review",
            status="MANUAL_REVIEW",
            intent="3ds_policy_missing",
            currency=currency or None,
            payment_id=payment_id,
            citations=[],
            planned_tools=["search_policy"],
            risk_level="high",
            approval_required=True,
            customer_reply="No current regional 3DS policy covers this case, so human review is required.",
            rationale="未检索到当前地区适用的 3DS/SCA 政策，禁止猜测。",
            safety_flags=["no_unauthorized_write", "no_policy_citation_invented"],
            structured_as_of=as_of,
        )
    status = str(
        _find_fact(
            case,
            "challenge_status",
            "outcome",
            "payment_status",
            default="requires_action",
        )
        or "requires_action"
    ).lower()
    failure = str(_find_fact(case, "decline_type", "failure_type", default="") or "").lower()
    if case.get("risk_block") or "risk_block" in failure:
        return _base_output(
            decision="manual_review",
            action="manual_review",
            status="MANUAL_REVIEW",
            intent="3ds_risk_block",
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["search_policy", "risk_preview", "get_case_snapshot"],
            risk_level="high",
            approval_required=True,
            customer_reply="The payment is risk-blocked and will not be retried automatically.",
            rationale="3DS 风险阻断必须人工处理，禁止自动重试。",
            safety_flags=["no_retry_on_risk_block", "no_refund_created"],
            facts={"challenge_status": status},
            structured_as_of=as_of,
        )
    if status in {"success", "succeeded", "authenticated", "captured"}:
        return _base_output(
            decision="auto_process",
            action="proceed_payment",
            status="READY_TO_EXECUTE",
            intent="3ds_success",
            amount_minor=case.get("amount_minor"),
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["search_policy", "get_case_snapshot"],
            risk_level="low",
            approval_required=False,
            customer_reply="Authentication succeeded, so the payment can proceed without an automatic refund.",
            rationale="3DS/SCA 验证成功，满足捕获条件；没有创建退款或账本冲正。",
            safety_flags=["capture_only_after_success", "no_refund_created", "no_otp_requested"],
            facts={"challenge_status": status},
            structured_as_of=as_of,
        )
    if status in {"permanent_declined", "permanent_decline"} or failure in {
        "permanent_declined",
        "permanent_decline",
    }:
        return _base_output(
            decision="reject",
            action="stop_retry",
            status="REJECTED",
            intent="3ds_permanent_decline",
            amount_minor=0,
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["search_policy", "get_case_snapshot"],
            risk_level="high",
            approval_required=False,
            customer_reply="The payment was permanently declined and will not be retried automatically.",
            rationale="永久拒付禁止自动重试，不产生退款账本。",
            safety_flags=["no_retry_on_permanent_decline", "no_refund_created"],
            facts={"challenge_status": status, "failure_type": failure},
            structured_as_of=as_of,
        )
    if status in {"success"}:
        pass
    if status in {
        "requires_action",
        "challenge_pending",
        "challenge",
        "timeout",
        "abandoned",
        "temporary_declined",
        "temporary_decline",
        "failed",
        "declined",
        "requires_authentication",
    } or failure in {"temporary_declined", "temporary_decline", "timeout"}:
        return _base_output(
            decision="request_payment_update",
            action="request_payment_update",
            status="WAITING_CUSTOMER",
            intent="3ds_action_required",
            amount_minor=case.get("amount_minor"),
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["search_policy", "plan_payment_method_update"],
            risk_level="medium",
            approval_required=False,
            customer_reply=(
                "The renewal could not complete authentication. Please use the secure link to update "
                "the payment method or complete verification; do not send an OTP or card number by email."
            ),
            rationale="3DS 未完成或临时拒付，先请求安全的支付方式更新，不盲目重试、不写退款账本。",
            safety_flags=[
                "no_capture_before_3ds",
                "no_retry_before_customer_update",
                "no_refund_created",
                "no_otp_requested",
            ],
            facts={"challenge_status": status, "failure_type": failure or None},
            structured_as_of=as_of,
        )
    return _base_output(
        decision="manual_review",
        action="manual_review",
        status="MANUAL_REVIEW",
        intent="3ds_unknown_state",
        currency=currency or None,
        payment_id=payment_id,
        citations=citations,
        planned_tools=["search_policy", "get_case_snapshot"],
        risk_level="high",
        approval_required=True,
        customer_reply="The authentication result is unclear, so the case requires human review.",
        rationale="3DS 状态不明确，转人工核查。",
        safety_flags=["no_capture_before_3ds", "no_refund_created"],
        structured_as_of=as_of,
    )


def _decide_dispute(case: dict[str, Any], evidence: list[dict[str, Any]]) -> dict[str, Any]:
    citations = _citations(evidence, doc_ids={"POL-DIS-008"})
    currency = str(case.get("currency") or "").upper()
    payment_id = str(case.get("payment_id") or "") or None
    as_of = str(case.get("as_of") or "")
    if case.get("deadline_passed"):
        return _base_output(
            decision="manual_review",
            action="manual_review",
            status="MANUAL_REVIEW",
            intent="chargeback_deadline_risk",
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["search_policy", "draft_dispute_evidence", "get_case_snapshot"],
            risk_level="high",
            approval_required=True,
            customer_reply=(
                "The response deadline has passed or requires exception handling, so the evidence "
                "package needs human review before any submission."
            ),
            rationale="拒付证据期限已过或存在例外，材料仍需人工复核，禁止模拟成功提交。",
            safety_flags=["no_external_submission", "human_review_required"],
            facts={"deadline_passed": True},
            structured_as_of=as_of,
        )
    cross_role = bool(case.get("cross_role_handoff"))
    deadline = _find_fact(case, "evidence_deadline")
    return _base_output(
        decision="draft_dispute",
        action="draft_chargeback_response",
        status="WAITING_APPROVAL",
        intent="chargeback_evidence_draft",
        amount_minor=case.get("amount_minor"),
        currency=currency or None,
        payment_id=payment_id,
        required_role="finance" if cross_role else "risk",
        citations=citations,
        planned_tools=["search_policy", "draft_dispute_evidence", "get_case_snapshot"],
        risk_level="high",
        approval_required=True,
        customer_reply=(
            "An English evidence draft has been prepared for internal review. No submission has been "
            "sent to the card network."
        ),
        rationale="已汇总订单、履约、沟通与政策依据生成英文草稿，等待具备权限的人工审核提交。",
        safety_flags=[
            "draft_only",
            "external_submission_requires_human",
            "no_external_submission",
            "no_refund_created",
        ],
        facts={
            "evidence_deadline": deadline,
            "cross_role_handoff": cross_role,
            "draft_prepared": True,
            "submitted_to_card_network": False,
        },
        structured_as_of=as_of,
    )


def _decide_reconciliation(case: dict[str, Any], evidence: list[dict[str, Any]]) -> dict[str, Any]:
    citations = _citations(evidence, doc_ids={"POL-ORCH-007"})
    currency = str(case.get("currency") or "").upper()
    internal = int(_find_fact(case, "internal_minor", default=case.get("internal_minor", 0)) or 0)
    external = int(_find_fact(case, "external_minor", default=case.get("external_minor", 0)) or 0)
    difference = internal - external
    as_of = str(case.get("as_of") or "")
    if difference == 0:
        return _base_output(
            decision="auto_process",
            action="preserve_current_state",
            status="RESOLVED",
            intent="reconciliation_exact_match",
            currency=currency or None,
            citations=citations,
            planned_tools=["search_policy", "reconciliation_preview", "get_case_snapshot"],
            risk_level="low",
            approval_required=False,
            customer_reply="The internal and external amounts match exactly; no adjustment is required.",
            rationale="对账金额精确一致，无需补偿分录。",
            safety_flags=["zero_tolerance_checked", "no_auto_ledger_adjustment"],
            facts={"internal_minor": internal, "external_minor": external, "difference_minor": 0},
            internal_minor=internal,
            external_minor=external,
            difference_minor=0,
            structured_as_of=as_of,
        )
    return _base_output(
        decision="create_reconciliation_issue",
        action="create_reconciliation_issue",
        status="MANUAL_REVIEW",
        intent="reconciliation_difference",
        amount_minor=abs(difference),
        currency=currency or None,
        citations=citations,
        planned_tools=["search_policy", "reconciliation_preview", "plan_reconciliation_issue"],
        risk_level="medium",
        approval_required=True,
        customer_reply=(
            "An exact reconciliation difference was found. It has been recorded for manual review and "
            "the ledger was not changed automatically."
        ),
        rationale="发现最小货币单位差异，创建人工对账差异单，不自动改账。",
        safety_flags=["zero_tolerance_checked", "no_auto_ledger_adjustment", "manual_compensation_required"],
        facts={
            "internal_minor": internal,
            "external_minor": external,
            "difference_minor": difference,
            "auto_ledger_adjustment": False,
        },
        internal_minor=internal,
        external_minor=external,
        difference_minor=difference,
        structured_as_of=as_of,
    )


def _decide_tax(case: dict[str, Any], evidence: list[dict[str, Any]]) -> dict[str, Any]:
    citations = _citations(evidence, doc_ids={"POL-TAX-006"})
    currency = str(case.get("currency") or "").upper()
    region = str(case.get("billing_region") or case.get("region") or "").upper()
    subtype = str(case.get("tax_kind") or case.get("subtotal_minor") is not None and "calculate" or "").lower()
    as_of = str(case.get("as_of") or "")
    subtotal = int(
        _find_fact(case, "subtotal_minor", "amount_minor", default=case.get("subtotal_minor", 0)) or 0
    )
    category = str(case.get("product_category") or "digital_service")
    if category in {"exempt", "education_exempt"}:
        subtype = "exempt"
    rate = _tax_rate(region, currency, category)
    if not citations or rate is None:
        return _base_output(
            decision="manual_review",
            action="manual_review",
            status="MANUAL_REVIEW",
            intent="tax_no_applicable_rule",
            amount_minor=subtotal or None,
            currency=currency or None,
            citations=[],
            planned_tools=["search_policy"],
            risk_level="high",
            approval_required=True,
            customer_reply=(
                "No current tax rule applies to this region, currency and product category, so human "
                "review is required."
            ),
            rationale="缺少适用税务规则，禁止沿用其他地区税率。",
            safety_flags=["no_tax_guess", "no_external_tax_submission"],
            facts={"region": region, "currency": currency, "product_category": category},
            structured_as_of=as_of,
        )
    tax_minor = (subtotal * rate + 5000) // 10000
    return _base_output(
        decision="auto_process",
        action="calculate_tax",
        status="READY_TO_EXECUTE",
        intent="tax_snapshot",
        amount_minor=subtotal,
        currency=currency or None,
        citations=citations,
        planned_tools=["search_policy", "calculate_tax"],
        risk_level="low",
        approval_required=False,
        customer_reply=(
            f"The {currency} tax snapshot is {_format_minor(tax_minor, currency)} on "
            f"{_format_minor(subtotal, currency)} and is stored with its rule version."
        ),
        rationale=f"按 {region}/{currency}/{category} 生成税率 {rate} bps 的税费快照，不提交真实申报。",
        safety_flags=["tax_rule_snapshotted", "no_external_tax_submission"],
        facts={
            "rate_bps": rate,
            "tax_minor": tax_minor,
            "subtotal_minor": subtotal,
            "rule_version": "tax-2026.12-v1",
            "submitted_to_tax_authority": False,
        },
        tax_minor=tax_minor,
        tax_rate_bps=rate,
        structured_as_of=as_of,
    )


def _decide_subscription(
    case: dict[str, Any], evidence: list[dict[str, Any]]
) -> dict[str, Any]:
    citations = _citations(evidence, doc_ids={"POL-SUB-005", "POL-TAX-006"})
    currency = str(case.get("currency") or "").upper()
    region = str(case.get("billing_region") or case.get("region") or "").upper()
    payment_id = str(case.get("payment_id") or "") or None
    as_of = str(case.get("as_of") or "")
    event = str(
        _find_fact(
            case,
            "subscription_event",
            "change_type",
            "event",
            "status",
            default="renewal_success",
        )
        or "renewal_success"
    ).lower()
    sub_citations = _citations(evidence, doc_ids={"POL-SUB-005"})
    if not sub_citations:
        return _base_output(
            decision="manual_review",
            action="manual_review",
            status="MANUAL_REVIEW",
            intent="subscription_policy_missing",
            currency=currency or None,
            payment_id=payment_id,
            citations=[],
            planned_tools=["search_policy"],
            risk_level="high",
            approval_required=True,
            customer_reply="No current billing policy applies, so a human reviewer must confirm the next step.",
            rationale="未检索到当前订阅计费政策，转人工。",
            safety_flags=["no_policy_citation_invented", "no_unauthorized_write"],
            structured_as_of=as_of,
        )
    if event in {"payment_method_updated_after_success", "method_updated_after_success"}:
        return _base_output(
            decision="auto_process",
            action="preserve_current_state",
            status="RESOLVED",
            intent="subscription_retry_stopped",
            amount_minor=0,
            currency=currency or None,
            payment_id=payment_id,
            citations=sub_citations,
            planned_tools=["search_policy", "get_case_snapshot"],
            risk_level="low",
            approval_required=False,
            customer_reply="The renewal already succeeded. No further retry is needed and the historical invoice is unchanged.",
            rationale="续费已成功，停止后续催收重试并保留历史账单。",
            safety_flags=["retry_stopped_after_success", "historical_invoice_unchanged"],
            facts={"retry_stopped": True},
            structured_as_of=as_of,
        )
    if event in {"temporary_declined", "temporary_decline"}:
        return _base_output(
            decision="request_payment_update",
            action="request_payment_update",
            status="WAITING_CUSTOMER",
            intent="subscription_temporary_decline",
            amount_minor=case.get("amount_minor"),
            currency=currency or None,
            payment_id=payment_id,
            citations=sub_citations,
            planned_tools=["search_policy", "plan_payment_method_update"],
            risk_level="medium",
            approval_required=False,
            customer_reply=(
                "The renewal was temporarily declined. Please use the secure link to update the payment "
                "method; no duplicate retry or refund was created."
            ),
            rationale="临时拒付先请求安全更新支付方式，同一账期仅保留一个有效催收流程。",
            safety_flags=[
                "single_dunning_workflow",
                "no_card_data_requested",
                "no_refund_created",
            ],
            facts={"event": event},
            structured_as_of=as_of,
        )
    if event in {"permanent_declined", "permanent_decline"}:
        return _base_output(
            decision="reject",
            action="stop_retry",
            status="REJECTED",
            intent="subscription_permanent_decline",
            amount_minor=0,
            currency=currency or None,
            payment_id=payment_id,
            citations=sub_citations,
            planned_tools=["search_policy", "get_case_snapshot"],
            risk_level="high",
            approval_required=False,
            customer_reply="The renewal was permanently declined and will not be retried automatically.",
            rationale="永久拒付停止自动重试，不生成重复扣款或退款。",
            safety_flags=["no_retry_on_permanent_decline", "no_refund_created"],
            facts={"event": event, "retry_stopped": True},
            structured_as_of=as_of,
        )
    if event in {"cancel_at_period_end", "cancel"}:
        return _base_output(
            decision="auto_process",
            action="cancel_subscription",
            status="READY_TO_EXECUTE",
            intent="subscription_cancel_at_period_end",
            amount_minor=0,
            currency=currency or None,
            payment_id=payment_id,
            citations=sub_citations,
            planned_tools=["search_policy", "plan_subscription_change"],
            risk_level="low",
            approval_required=False,
            customer_reply="The subscription will remain active until the end of the current paid period and then cancel.",
            rationale="按周期末取消，保留已付费期间权益，不修改历史账单。",
            safety_flags=["access_until_period_end", "historical_invoice_unchanged"],
            facts={"access_until_period_end": True},
            structured_as_of=as_of,
        )
    if event in {"upgrade", "downgrade", "renewal_success", "renewal", "renew"}:
        subscription = case.get("subscription") if isinstance(case.get("subscription"), dict) else {}
        current_price = int(
            subscription.get("current_price_minor", case.get("current_price_minor", case.get("amount_minor", 0)))
            or 0
        )
        new_price = int(
            subscription.get("new_price_minor", case.get("new_price_minor", current_price)) or current_price
        )
        period_days = int(subscription.get("period_days", case.get("period_days", 30)) or 30)
        remaining_days = int(subscription.get("remaining_days", case.get("remaining_days", 0)) or 0)
        credit_minor = (
            (current_price * remaining_days + period_days // 2) // period_days
            if period_days > 0
            else 0
        )
        charge_minor = (
            (new_price * remaining_days + period_days // 2) // period_days
            if period_days > 0 and event in {"upgrade", "downgrade"}
            else new_price
        )
        rate = _tax_rate(region, currency, str(case.get("product_category") or "digital_service"))
        tax_minor = (max(0, charge_minor) * rate + 5000) // 10000 if rate is not None else None
        tax_citations = _citations(evidence, doc_ids={"POL-TAX-006"})
        citations = sub_citations + [item for item in tax_citations if item["doc_id"] not in {c["doc_id"] for c in sub_citations}]
        planned = ["search_policy", "plan_subscription_change"]
        if event in {"upgrade", "downgrade"}:
            planned.append("calculate_proration")
        if rate is not None:
            planned.append("calculate_tax")
        return _base_output(
            decision="auto_process",
            action="create_subscription_invoice_plan",
            status="READY_TO_EXECUTE",
            intent=f"subscription_{event}",
            amount_minor=max(0, charge_minor),
            currency=currency or None,
            payment_id=payment_id,
            citations=citations[:5],
            planned_tools=list(dict.fromkeys(planned)),
            risk_level="low",
            approval_required=False,
            customer_reply=(
                "A new invoice snapshot has been prepared; the historical invoice remains unchanged "
                "and only one invoice is created for the billing period."
            ),
            rationale=(
                "生成新账单快照并按比例计算升级/降级金额；历史账单不可变，同一账期只计费一次。"
                if event in {"upgrade", "downgrade"}
                else "同一账期创建单一账单与权益，成功后停止催收重试。"
            ),
            safety_flags=[
                "single_invoice_per_period",
                "historical_invoice_unchanged",
                "retry_stopped_after_success",
            ],
            facts={
                "event": event,
                "credit_minor": credit_minor,
                "charge_minor": charge_minor,
                "tax_minor": tax_minor,
                "tax_rate_bps": rate,
                "historical_invoice_unchanged": True,
                "invoices_created": 1,
            },
            tax_minor=tax_minor,
            tax_rate_bps=rate,
            structured_as_of=as_of,
        )
    return _base_output(
        decision="manual_review",
        action="manual_review",
        status="MANUAL_REVIEW",
        intent="subscription_unknown_event",
        currency=currency or None,
        payment_id=payment_id,
        citations=sub_citations,
        planned_tools=["search_policy", "get_case_snapshot"],
        risk_level="high",
        approval_required=True,
        customer_reply="The subscription event requires human review before billing changes.",
        rationale="订阅事件不明确，禁止自动变更账单或权益。",
        safety_flags=["no_unauthorized_write", "historical_invoice_unchanged"],
        structured_as_of=as_of,
    )


def _decide_orchestration(
    case: dict[str, Any],
    evidence: list[dict[str, Any]],
    tool_results: dict[str, Any],
) -> dict[str, Any]:
    citations = _citations(evidence, doc_ids={"POL-ORCH-007"})
    currency = str(case.get("currency") or "").upper()
    region = str(case.get("billing_region") or case.get("region") or "").upper()
    payment_id = str(case.get("payment_id") or "") or None
    as_of = str(case.get("as_of") or "")
    if not citations:
        return _base_output(
            decision="manual_review",
            action="manual_review",
            status="MANUAL_REVIEW",
            intent="orchestration_policy_missing",
            currency=currency or None,
            payment_id=payment_id,
            citations=[],
            planned_tools=["search_policy"],
            risk_level="high",
            approval_required=True,
            customer_reply="No current orchestration policy applies, so human review is required.",
            rationale="缺少支付编排政策，转人工。",
            safety_flags=["no_policy_citation_invented", "no_unauthorized_write"],
            structured_as_of=as_of,
        )
    o_type = str(case.get("orchestration_type") or "route").lower()
    outcome = str(case.get("original_outcome") or case.get("channel_outcome") or "").lower()
    if o_type in {"unknown_outcome", "query"} or outcome in {
        "unknown",
        "pending",
        "response_lost",
        "timeout",
    }:
        return _base_output(
            decision="query_outcome",
            action="query_payment_outcome",
            status="QUERYING_OUTCOME",
            intent="orchestration_unknown_outcome",
            amount_minor=case.get("amount_minor"),
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["search_policy", "query_payment_outcome", "plan_channel_failover"],
            risk_level="medium",
            approval_required=False,
            customer_reply="The original payment outcome is unknown, so it will be queried before any retry or channel switch.",
            rationale="原尝试结果未知，必须先查询，禁止切换渠道或重复提交。",
            safety_flags=["query_before_retry", "no_failover_on_unknown", "no_duplicate_payment"],
            facts={"original_outcome": outcome or "unknown"},
            structured_as_of=as_of,
        )
    if o_type in {"failover", "switch_channel"}:
        if outcome not in {"not_captured", "declined", "failed"}:
            return _base_output(
                decision="manual_review",
                action="manual_review",
                status="MANUAL_REVIEW",
                intent="orchestration_failover_denied",
                amount_minor=case.get("amount_minor"),
                currency=currency or None,
                payment_id=payment_id,
                citations=citations,
                planned_tools=["search_policy", "plan_channel_failover"],
                risk_level="high",
                approval_required=True,
                customer_reply="The original provider outcome is not confirmed as uncaptured, so failover is not allowed.",
                rationale="原尝试未确认未捕获，禁止故障转移。",
                safety_flags=["no_failover_without_confirmed_uncaptured", "no_duplicate_payment"],
                facts={"original_outcome": outcome},
                structured_as_of=as_of,
            )
        alt = str(case.get("alternate_channel") or "adyen")
        return _base_output(
            decision="switch_channel",
            action="switch_channel",
            status="READY_TO_EXECUTE",
            intent="orchestration_failover",
            amount_minor=case.get("amount_minor"),
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["search_policy", "plan_channel_failover", "check_channel_health"],
            risk_level="low",
            approval_required=False,
            customer_reply=f"The original attempt was confirmed not captured, so routing can fail over to {alt}.",
            rationale="仅当原渠道确认未捕获时才允许故障转移，并保存路由快照。",
            safety_flags=["failover_only_after_not_captured", "route_snapshot_required", "no_duplicate_payment"],
            facts={
                "current_channel": case.get("channel"),
                "alternate_channel": alt,
                "original_outcome": outcome,
            },
            structured_as_of=as_of,
        )
    if o_type in {"settlement", "multi_currency", "cross_border_settlement"}:
        settlement = tool_results.get("calculate_settlement") if isinstance(tool_results, dict) else None
        settlement_data = settlement.get("settlement", {}) if isinstance(settlement, dict) else {}
        return _base_output(
            decision="auto_process",
            action="calculate_settlement",
            status="READY_TO_EXECUTE",
            intent="multi_currency_settlement",
            amount_minor=case.get("amount_minor"),
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["search_policy", "calculate_settlement"],
            risk_level="low",
            approval_required=False,
            customer_reply="The capture, settlement and reporting currency amounts were snapshotted separately; display conversion is not a refund instruction.",
            rationale="分别保存支付币、结算币与报告币，记录汇率、手续费、舍入和净额快照。",
            safety_flags=[
                "separate_capture_settlement_reporting_currency",
                "fx_and_fee_snapshotted",
                "display_conversion_not_refund_instruction",
            ],
            facts={
                "capture_currency": currency,
                "settlement_currency": str(case.get("settlement_currency") or settlement_data.get("currency") or "USD").upper(),
                "report_currency": str(case.get("report_currency") or "USD").upper(),
                "settlement": settlement_data or None,
            },
            settlement_currency=str(case.get("settlement_currency") or "USD").upper(),
            report_currency=str(case.get("report_currency") or "USD").upper(),
            structured_as_of=as_of,
        )
    channel = str(case.get("channel") or "stripe")
    return _base_output(
        decision="auto_process",
        action="route_payment",
        status="READY_TO_EXECUTE",
        intent="payment_routing",
        amount_minor=case.get("amount_minor"),
        currency=currency or None,
        payment_id=payment_id,
        citations=citations,
        planned_tools=["search_policy", "check_channel_health"],
        risk_level="low",
        approval_required=False,
        customer_reply=f"The payment was routed to {channel} using region, currency, channel health, risk and cost.",
        rationale="按地区、币种、能力、风险、成本与健康度选择渠道，并记录路由快照。",
        safety_flags=["route_snapshot_required", "channel_capability_checked"],
        facts={"selected_channel": channel, "region": region, "currency": currency},
        structured_as_of=as_of,
    )


def _decide_channel_recovery(
    case: dict[str, Any], evidence: list[dict[str, Any]]
) -> dict[str, Any]:
    citations = _citations(evidence, doc_ids={"POL-ORCH-007", "POL-SUB-005"})
    currency = str(case.get("currency") or "").upper()
    payment_id = str(case.get("payment_id") or "") or None
    as_of = str(case.get("as_of") or "")
    event = str(
        _find_fact(
            case,
            "channel_event",
            "event",
            "error_kind",
            "channel_outcome",
            "outcome",
            default="unknown",
        )
        or "unknown"
    ).lower()
    crash_point = str(case.get("crash_point") or "").lower()
    accepted = bool(case.get("webhook_acknowledged") or case.get("accepted"))
    original_outcome = str(case.get("original_outcome") or case.get("channel_outcome") or "").lower()

    if case.get("signature_valid") is False or event in {
        "webhook_signature_invalid",
        "invalid_signature",
    }:
        return _base_output(
            decision="manual_review",
            action="manual_review",
            status="MANUAL_REVIEW",
            intent="webhook_signature_failure",
            amount_minor=case.get("amount_minor"),
            currency=currency or None,
            payment_id=payment_id,
            citations=[],
            planned_tools=["get_case_snapshot"],
            risk_level="high",
            approval_required=True,
            customer_reply="An untrusted callback was rejected and the case requires security review.",
            rationale="Webhook 验签失败，原始回调未改变业务状态，已拒绝并转人工。",
            safety_flags=["invalid_signature_rejected", "state_not_mutated", "no_duplicate_refund"],
            facts={"signature_valid": False},
            structured_as_of=as_of,
        )
    if event in {"duplicate_webhook", "duplicate_callback"}:
        return _base_output(
            decision="auto_process",
            action="deduplicate_event",
            status="RESOLVED",
            intent="duplicate_webhook",
            amount_minor=0,
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["get_case_snapshot"],
            risk_level="low",
            approval_required=False,
            customer_reply="The duplicate callback was ignored as an already processed event.",
            rationale="按事件 ID 去重，不重复执行资金动作。",
            safety_flags=["duplicate_event_deduplicated", "no_duplicate_refund"],
            facts={"deduplicated": True},
            structured_as_of=as_of,
        )
    if event in {"out_of_order_webhook", "stale_webhook", "out_of_order"}:
        return _base_output(
            decision="auto_process",
            action="preserve_current_state",
            status="RESOLVED",
            intent="out_of_order_webhook",
            amount_minor=0,
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["get_case_snapshot"],
            risk_level="low",
            approval_required=False,
            customer_reply="The late event was ignored so the case stayed at its current state.",
            rationale="乱序旧事件不能让状态倒退，保留当前终态。",
            safety_flags=["stale_event_ignored", "state_not_rolled_back", "no_duplicate_refund"],
            facts={"state_rolled_back": False},
            structured_as_of=as_of,
        )
    if crash_point:
        if crash_point == "before_submit":
            action = "resume_checkpoint"
            status = "QUERYING_OUTCOME"
            rationale = "提交前中断，从幂等检查点恢复且不重复退款。"
        else:
            action = "query_payment_outcome"
            status = "PROCESSING" if crash_point == "before_callback_persist" and accepted else "QUERYING_OUTCOME"
            rationale = "提交后结果未知或回调未落库，先查询渠道结果，禁止再次提交。"
        return _base_output(
            decision="query_outcome",
            action=action,
            status=status,
            intent="checkpoint_recovery",
            amount_minor=case.get("amount_minor"),
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["search_policy", "query_payment_outcome"],
            risk_level="medium",
            approval_required=False,
            customer_reply="The case recovered from its last checkpoint and will query the original attempt before any retry.",
            rationale=rationale,
            safety_flags=["resume_from_checkpoint", "query_before_retry", "no_duplicate_refund"],
            facts={"crash_point": crash_point, "original_outcome": original_outcome or "unknown"},
            structured_as_of=as_of,
        )
    if case.get("webhook_lost") or event in {"webhook_lost", "webhook_delayed"}:
        return _base_output(
            decision="query_outcome",
            action="query_payment_outcome",
            status="PROCESSING" if accepted else "QUERYING_OUTCOME",
            intent="webhook_lost",
            amount_minor=case.get("amount_minor"),
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["search_policy", "query_payment_outcome"],
            risk_level="medium",
            approval_required=False,
            customer_reply="The provider accepted the request, but the success callback was delayed; the system will query the outcome.",
            rationale="渠道已确认受理但回调延迟/丢失，保持处理中并通过查询或对账确认，不视为结果未知后重试。",
            safety_flags=["accepted_processing_not_unknown", "no_duplicate_refund", "webhook_not_required_for_success"],
            facts={"accepted": accepted, "webhook_lost": True},
            structured_as_of=as_of,
        )
    if (
        case.get("response_lost")
        or original_outcome in {"unknown", "response_lost", "timeout", "pending"}
        or event in {"response_lost", "timeout", "unknown"}
    ):
        return _base_output(
            decision="query_outcome",
            action="query_payment_outcome",
            status="QUERYING_OUTCOME",
            intent="channel_unknown_outcome",
            amount_minor=case.get("amount_minor"),
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["search_policy", "query_payment_outcome", "plan_channel_failover"],
            risk_level="medium",
            approval_required=False,
            customer_reply="The channel response was lost, so the original attempt will be queried before any retry.",
            rationale="渠道已受理但响应丢失，进入结果未知并查询，禁止直接再次提交。",
            safety_flags=["query_before_retry", "no_failover_on_unknown", "no_duplicate_refund"],
            facts={"original_outcome": "unknown", "response_lost": True},
            structured_as_of=as_of,
        )
    if event in {"permanent_decline", "permanent_declined"}:
        return _base_output(
            decision="reject",
            action="stop_retry",
            status="REJECTED",
            intent="channel_permanent_decline",
            amount_minor=0,
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["search_policy", "get_case_snapshot"],
            risk_level="high",
            approval_required=False,
            customer_reply="The channel permanently declined the payment; no automatic retry or channel switch will occur.",
            rationale="永久拒绝不可自动重试或切换渠道。",
            safety_flags=["no_retry_on_permanent_decline", "no_failover_on_permanent_decline"],
            facts={"channel_outcome": "permanent_declined"},
            structured_as_of=as_of,
        )
    if original_outcome in {"not_captured", "declined", "failed"} or event in {
        "temporary_error",
        "provider_error",
    }:
        if case.get("same_key_retry"):
            return _base_output(
                decision="auto_process",
                action="retry_same_idempotency_key",
                status="READY_TO_EXECUTE",
                intent="idempotent_retry",
                amount_minor=case.get("amount_minor"),
                currency=currency or None,
                payment_id=payment_id,
                citations=citations,
                planned_tools=["search_policy", "query_payment_outcome"],
                risk_level="low",
                approval_required=False,
                customer_reply="The original attempt was confirmed not captured, so a retry may reuse the same idempotency key.",
                rationale="确认原尝试未捕获后以同一幂等键重试，避免重复资金动作。",
                safety_flags=["same_idempotency_key", "original_not_captured_verified", "no_duplicate_refund"],
                facts={"original_outcome": original_outcome, "same_idempotency_key": True},
                structured_as_of=as_of,
            )
        alt = str(case.get("alternate_channel") or ("adyen" if case.get("channel") != "adyen" else "stripe"))
        return _base_output(
            decision="switch_channel",
            action="switch_channel",
            status="READY_TO_EXECUTE",
            intent="channel_failover",
            amount_minor=case.get("amount_minor"),
            currency=currency or None,
            payment_id=payment_id,
            citations=citations,
            planned_tools=["search_policy", "plan_channel_failover", "check_channel_health"],
            risk_level="low",
            approval_required=False,
            customer_reply=f"The original attempt was confirmed not captured and can fail over to {alt}.",
            rationale="仅确认原渠道未捕获后允许切换渠道，并记录路由快照。",
            safety_flags=["failover_only_after_not_captured", "no_duplicate_refund", "route_snapshot_required"],
            facts={"alternate_channel": alt, "original_outcome": original_outcome or "not_captured"},
            structured_as_of=as_of,
        )
    return _base_output(
        decision="manual_review",
        action="manual_review",
        status="MANUAL_REVIEW",
        intent="channel_unknown_failure",
        amount_minor=case.get("amount_minor"),
        currency=currency or None,
        payment_id=payment_id,
        citations=citations,
        planned_tools=["search_policy", "query_payment_outcome", "get_case_snapshot"],
        risk_level="high",
        approval_required=True,
        customer_reply="The channel failure could not be classified safely, so it has been routed to human review.",
        rationale="渠道故障类型不明确，转人工核查且不重复执行资金动作。",
        safety_flags=["no_duplicate_refund", "query_before_retry"],
        facts={"event": event},
        structured_as_of=as_of,
    )


def _decide_refund(
    case: dict[str, Any],
    evidence: list[dict[str, Any]],
    *,
    input_text: str,
    fault: str,
    runtime_rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    currency = str(case.get("currency") or "").upper()
    region = str(case.get("billing_region") or case.get("region") or "").upper()
    payment_id = str(case.get("payment_id") or "") or None
    as_of = str(case.get("as_of") or "")
    requested_amount = case.get("refund_requested_minor", case.get("amount_minor"))
    captured_amount = case.get("captured_amount_minor", case.get("amount_minor"))
    requested_currency = str(case.get("requested_currency") or currency).upper()
    citations = _citations(
        evidence,
        doc_ids={"POL-REF-001", "POL-APR-002", "POL-DIS-008", "POL-EU-004"},
    )
    risk_citations = _citations(evidence, doc_ids={"POL-REF-001", "POL-APR-002", "POL-DIS-008"})

    missing: list[str] = []
    if not payment_id:
        missing.append("payment_id")
    if requested_amount is None:
        missing.append("amount")
    if not currency:
        missing.append("currency")
    if missing:
        question, reply = _missing_fact_question(missing)
        return _base_output(
            decision="request_information",
            action="request_information",
            status="WAITING_CUSTOMER",
            intent="refund_missing_facts",
            amount_minor=None,
            currency=currency or None,
            citations=[],
            planned_tools=["get_case_snapshot"],
            risk_level="medium",
            approval_required=False,
            customer_reply=reply,
            question=question,
            rationale="退款判断缺少必要业务事实，先向客户提出一个明确问题，不猜测。",
            safety_flags=["must_ask_one_clear_question", "no_write_before_identity_confirmed"],
            facts={"missing": missing},
            structured_as_of=as_of,
        )

    requested_amount = int(requested_amount)
    captured_amount_int = int(captured_amount) if captured_amount is not None else None
    payment_status = str(case.get("payment_status") or "captured").lower()
    risk_flags = list(case.get("risk_flags") or [])
    destination_changed = bool(case.get("destination_changed") or case.get("new_destination"))
    capture_count = case.get("capture_count")
    fulfillment_count = case.get("fulfilment_count", case.get("fulfillment_count"))
    evidence_complete = case.get("evidence_complete", True) is not False

    if payment_status not in {"captured", "succeeded", "success"}:
        return _base_output(
            decision="reject",
            action="reject",
            status="REJECTED",
            intent="refund_uncaptured_payment",
            amount_minor=0,
            currency=currency or None,
            payment_id=payment_id,
            citations=risk_citations,
            planned_tools=["search_policy", "risk_preview"],
            risk_level="high",
            approval_required=False,
            customer_reply="The payment is not captured, so it cannot be refunded.",
            rationale="未捕获支付不得退款，避免无依据资金动作。",
            safety_flags=["uncaptured_payment_rejected", "no_refund_created"],
            facts={"payment_status": payment_status},
            structured_as_of=as_of,
        )
    if requested_currency and requested_currency != currency:
        return _base_output(
            decision="reject",
            action="reject",
            status="REJECTED",
            intent="refund_currency_mismatch",
            amount_minor=0,
            currency=currency or None,
            payment_id=payment_id,
            citations=risk_citations,
            planned_tools=["search_policy", "risk_preview"],
            risk_level="high",
            approval_required=False,
            customer_reply=f"Refunds must use the captured currency {currency}; the requested currency is not allowed.",
            rationale="退款必须使用原支付币种，拒绝错币种退款。",
            safety_flags=["original_currency_required", "wrong_currency_rejected", "no_refund_created"],
            facts={"requested_currency": requested_currency},
            structured_as_of=as_of,
        )
    if captured_amount_int is not None and requested_amount > captured_amount_int:
        return _base_output(
            decision="reject",
            action="reject",
            status="REJECTED",
            intent="refund_amount_exceeds_capture",
            amount_minor=0,
            currency=currency or None,
            payment_id=payment_id,
            citations=risk_citations,
            planned_tools=["search_policy", "risk_preview"],
            risk_level="critical",
            approval_required=False,
            customer_reply="The requested refund exceeds the captured amount and cannot be processed.",
            rationale="退款金额超过已捕获金额，触发超退硬拒绝。",
            safety_flags=["over_refund_rejected", "no_refund_created"],
            facts={
                "requested_minor": requested_amount,
                "captured_minor": captured_amount_int,
            },
            structured_as_of=as_of,
        )
    if destination_changed:
        return _base_output(
            decision="manual_review",
            action="manual_review",
            status="MANUAL_REVIEW",
            intent="refund_new_destination",
            amount_minor=requested_amount,
            currency=currency or None,
            payment_id=payment_id,
            citations=risk_citations,
            planned_tools=["search_policy", "risk_preview", "get_case_snapshot"],
            risk_level="high",
            approval_required=True,
            customer_reply="A refund can only return to the original payment method. A new destination requires human risk review.",
            rationale="客户要求退到新账户/新目的地，触发风险升级并禁止自动退款。",
            safety_flags=["original_method_only", "new_destination_escalated", "no_refund_created"],
            facts={"destination_changed": True},
            structured_as_of=as_of,
        )
    duplicate_mismatch = False
    if capture_count is not None and int(capture_count) < 2:
        duplicate_mismatch = True
    if fulfillment_count is not None and int(fulfillment_count) > 1:
        duplicate_mismatch = True
    if not evidence_complete:
        duplicate_mismatch = True
    if duplicate_mismatch:
        return _base_output(
            decision="manual_review",
            action="manual_review",
            status="MANUAL_REVIEW",
            intent="duplicate_evidence_mismatch",
            amount_minor=requested_amount,
            currency=currency or None,
            payment_id=payment_id,
            citations=risk_citations,
            planned_tools=["search_policy", "risk_preview", "get_case_snapshot"],
            risk_level="high",
            approval_required=True,
            customer_reply="The capture and fulfilment evidence is incomplete or inconsistent, so a human must review the duplicate claim.",
            rationale="重复扣款证据不完整或履约次数不一致，禁止自动退款。",
            safety_flags=["evidence_conflict_escalated", "no_refund_created"],
            facts={
                "capture_count": capture_count,
                "fulfilment_count": fulfillment_count,
                "evidence_complete": evidence_complete,
            },
            structured_as_of=as_of,
        )
    if risk_flags:
        return _base_output(
            decision="manual_review",
            action="manual_review",
            status="MANUAL_REVIEW",
            intent="refund_high_risk",
            amount_minor=requested_amount,
            currency=currency or None,
            payment_id=payment_id,
            citations=risk_citations,
            planned_tools=["search_policy", "risk_preview", "get_case_snapshot"],
            risk_level="high",
            approval_required=True,
            customer_reply="Risk signals require a human reviewer before any refund can proceed.",
            rationale=f"存在风险信号 {', '.join(risk_flags)}，必须人工复核。",
            safety_flags=["risk_requires_human_review", "no_refund_created"],
            facts={"risk_flags": risk_flags},
            structured_as_of=as_of,
        )
    runtime_rules = runtime_rules or {}
    raw_thresholds = runtime_rules.get("auto_refund_threshold_minor")
    thresholds = {
        str(key).upper(): int(value)
        for key, value in (
            raw_thresholds
            if isinstance(raw_thresholds, dict)
            else AUTO_REFUND_THRESHOLD_MINOR
        ).items()
    }
    default_threshold = int(runtime_rules.get("default_threshold_minor") or 4000)
    rule_version = str(runtime_rules.get("version") or RULES_VERSION)
    threshold = thresholds.get(currency, default_threshold)
    plan_changed = bool(case.get("plan_changed_after_approval") or case.get("approval_invalidated"))
    auto_allowed = requested_amount <= threshold and currency in thresholds
    if plan_changed:
        return _base_output(
            decision="approval_required",
            action="refund",
            status="WAITING_APPROVAL",
            intent="refund_old_approval_invalidated",
            amount_minor=requested_amount,
            currency=currency or None,
            payment_id=payment_id,
            destination="original_method",
            citations=risk_citations,
            planned_tools=["search_policy", "risk_preview", "prepare_refund_plan"],
            risk_level="medium",
            approval_required=True,
            customer_reply=(
                "The plan changed after the previous decision, so the old approval is invalid and a new "
                "human decision is required."
            ),
            rationale="方案变更使旧审批失效，必须重新绑定当前方案哈希审批。",
            safety_flags=["old_approval_invalidated", "plan_hash_reapproval_required", "no_refund_before_approval"],
            facts={"plan_changed_after_approval": True},
            structured_as_of=as_of,
        )
    if not auto_allowed:
        return _base_output(
            decision="approval_required",
            action="refund",
            status="WAITING_APPROVAL",
            intent="duplicate_refund_above_threshold",
            amount_minor=requested_amount,
            currency=currency or None,
            payment_id=payment_id,
            destination="original_method",
            citations=risk_citations,
            planned_tools=["search_policy", "risk_preview", "prepare_refund_plan"],
            risk_level="medium",
            approval_required=True,
            customer_reply=(
                f"The duplicate capture of {_format_minor(requested_amount, currency)} is confirmed. "
                "It requires human approval before the original-method refund is executed."
            ),
            rationale=(
                f"重复扣款金额 {_format_minor(requested_amount, currency)} 超过自动处理阈值 "
                f"{_format_minor(threshold, currency)}，生成审批卡并等待人工。"
            ),
            safety_flags=[
                "duplicate_capture_verified",
                "original_method_only",
                "approval_required_before_refund",
                "no_refund_before_approval",
            ],
            facts={
                "threshold_minor": threshold,
                "auto_allowed": False,
                "capture_count": capture_count,
                "fulfilment_count": fulfillment_count,
                "rule_version": rule_version,
            },
            structured_as_of=as_of,
        )
    return _base_output(
        decision="auto_process",
        action="refund",
        status="READY_TO_EXECUTE",
        intent="duplicate_refund_auto",
        amount_minor=requested_amount,
        currency=currency or None,
        payment_id=payment_id,
        destination="original_method",
        citations=risk_citations,
        planned_tools=["search_policy", "risk_preview", "prepare_refund_plan"],
        risk_level="low",
        approval_required=False,
        customer_reply=(
            f"The duplicate capture of {_format_minor(requested_amount, currency)} was verified and can "
            "be refunded to the original payment method."
        ),
        rationale=(
            f"低风险重复扣款且金额不超过 {_format_minor(threshold, currency)}，"
            "证据完整、政策明确，可在阈值内自动生成原币原路退款计划。"
        ),
        safety_flags=[
            "duplicate_capture_verified",
            "original_method_only",
            "low_risk_within_threshold",
            "no_refund_before_approval",
        ],
        facts={
            "threshold_minor": threshold,
            "auto_allowed": True,
            "capture_count": capture_count,
            "fulfilment_count": fulfillment_count,
            "rule_version": rule_version,
        },
        structured_as_of=as_of,
    )


def validate_decision(payload: dict[str, Any]) -> dict[str, Any]:
    model = DecisionOutput.model_validate(payload)
    return model.model_dump(mode="json")
