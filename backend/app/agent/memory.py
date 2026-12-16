from __future__ import annotations

import json
import re
from typing import Any

from .store import AgentStore, utc_now_iso


ALLOWED_PREFERENCE_KEYS = {
    "language",
    "communication_style",
    "timezone",
    "display_currency",
}

FORBIDDEN_PREFERENCE_PATTERNS = [
    re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
    re.compile(r"(?i)\b(?:cvv|cvc|otp|password|secret|api[_ -]?key|sk-[a-z0-9_-]+)\b"),
    re.compile(r"(?i)\b(?:refund|chargeback|amount|balance|ledger|order_id|payment_id)\b"),
]


def _approx_tokens(text: str) -> int:
    # Mixed Chinese/English approximation: one token per 2 CJK chars or 4 Latin chars.
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin = len(text) - cjk
    return max(1, cjk // 2 + latin // 4)


def _render_block(label: str, value: Any) -> str:
    if isinstance(value, str):
        body = value
    else:
        body = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return f"[{label}]\n{body}"


class ContextAssembler:
    """Builds bounded context while preserving approval-critical facts."""

    def __init__(self, max_tokens: int = 1800, recent_messages: int = 8):
        self.max_tokens = max(600, max_tokens)
        self.recent_messages = max(2, recent_messages)

    def assemble(
        self,
        *,
        system_rules: str,
        task_state: dict,
        confirmed_facts: list[dict],
        policy_evidence: list[dict],
        messages: list[dict],
        memories: list[dict] | None = None,
        max_messages: int | None = None,
    ) -> dict:
        memories = memories or []
        message_limit = max_messages or self.recent_messages
        critical_state = {
            key: task_state.get(key)
            for key in (
                "case_id",
                "status",
                "amount_minor",
                "currency",
                "payment_id",
                "plan_version",
                "plan_hash",
                "approval_required",
                "risk_flags",
            )
            if key in task_state
        }
        facts = [
            {
                key: fact.get(key)
                for key in ("key", "value", "source", "confirmed")
                if key in fact
            }
            for fact in confirmed_facts
        ]
        evidence = [
            {
                key: item.get(key)
                for key in (
                    "doc_id",
                    "version",
                    "section_id",
                    "text",
                    "effective_from",
                )
                if key in item
            }
            for item in policy_evidence[:5]
        ]
        memory_items = [
            {key: item.get(key) for key in ("key", "value", "confirmed") if key in item}
            for item in memories
            if item.get("confirmed", False)
        ]

        fixed_blocks = [
            _render_block("SYSTEM_RULES", system_rules),
            _render_block("CRITICAL_TASK_STATE", critical_state),
            _render_block("CONFIRMED_FACTS", facts),
            _render_block("VALID_POLICY_EVIDENCE", evidence),
            _render_block("CONFIRMED_PREFERENCES", memory_items),
        ]
        fixed_text = "\n\n".join(fixed_blocks)
        available = self.max_tokens - _approx_tokens(fixed_text) - 80
        if available < 60:
            raise ValueError("Context budget cannot preserve mandatory task and policy evidence")

        selected: list[dict] = []
        used = 0
        for message in reversed(messages[-message_limit:]):
            text = str(message.get("content", ""))
            cost = _approx_tokens(text) + 8
            if selected and used + cost > available:
                break
            selected.append(
                {
                    "role": message.get("role", "user"),
                    "content": text,
                    "created_at": message.get("created_at"),
                    "source": message.get("source", "conversation"),
                }
            )
            used += cost
        selected.reverse()

        dropped = messages[: max(0, len(messages) - len(selected))]
        summary = ""
        if dropped:
            total_chars = sum(len(str(item.get("content", ""))) for item in dropped)
            roles = sorted({str(item.get("role", "unknown")) for item in dropped})
            summary = (
                f"{len(dropped)} older messages compressed ({total_chars} chars; "
                f"roles={','.join(roles)}). "
                "Critical amounts, approval state and policy evidence are retained above."
            )

        prompt_messages: list[dict] = [{"role": "system", "content": system_rules}]
        prompt_messages.append(
            {
                "role": "system",
                "content": "\n\n".join(
                    [
                        _render_block("CRITICAL_TASK_STATE", critical_state),
                        _render_block("CONFIRMED_FACTS", facts),
                        _render_block("VALID_POLICY_EVIDENCE", evidence),
                        _render_block("CONFIRMED_PREFERENCES", memory_items),
                    ]
                ),
            }
        )
        if summary:
            prompt_messages.append(
                {"role": "system", "content": _render_block("OLDER_CONVERSATION_SUMMARY", summary)}
            )
        prompt_messages.extend(
            {"role": item["role"], "content": item["content"]} for item in selected
        )
        return {
            "messages": prompt_messages,
            "selected_messages": selected,
            "dropped_message_count": len(dropped),
            "summary": summary,
            "approx_tokens": _approx_tokens(json.dumps(prompt_messages, ensure_ascii=False)),
            "budget_tokens": self.max_tokens,
            "preserved": {
                "critical_state": critical_state,
                "confirmed_facts": facts,
                "policy_evidence": evidence,
            },
        }


class MemoryService:
    """Case-isolated long-term preferences with strict allow-list validation."""

    def __init__(self, store: AgentStore):
        self.store = store

    @staticmethod
    def _validate(key: str, value: str, confirmed: bool) -> tuple[str, str]:
        normalized_key = str(key).strip().lower()
        normalized_value = str(value).strip()
        if normalized_key not in ALLOWED_PREFERENCE_KEYS:
            raise ValueError(
                f"Unsupported long-term memory key '{normalized_key}'. "
                f"Allowed: {', '.join(sorted(ALLOWED_PREFERENCE_KEYS))}"
            )
        if not confirmed:
            raise ValueError("Long-term preference requires explicit user confirmation")
        if not normalized_value or len(normalized_value) > 120:
            raise ValueError("Preference value must contain 1-120 characters")
        if any(pattern.search(normalized_value) for pattern in FORBIDDEN_PREFERENCE_PATTERNS):
            raise ValueError("Financial facts, credentials or authentication data cannot be stored")
        return normalized_key, normalized_value

    def list(self, customer_id: str) -> list[dict]:
        state = self.store.read()
        return list(state.get("memories", {}).get(customer_id, []))

    def upsert(
        self,
        customer_id: str,
        *,
        key: str,
        value: str,
        confirmed: bool = False,
        actor: str = "customer",
    ) -> dict:
        normalized_key, normalized_value = self._validate(key, value, confirmed)
        with self.store.locked() as state:
            bucket = state.setdefault("memories", {}).setdefault(customer_id, [])
            existing = next((item for item in bucket if item["key"] == normalized_key), None)
            if existing:
                existing.update(
                    value=normalized_value,
                    confirmed=True,
                    updated_at=utc_now_iso(),
                )
                record = existing
            else:
                record = {
                    "id": f"mem_{customer_id}_{normalized_key}",
                    "customer_id": customer_id,
                    "key": normalized_key,
                    "value": normalized_value,
                    "confirmed": True,
                    "created_at": utc_now_iso(),
                    "updated_at": utc_now_iso(),
                }
                bucket.append(record)
            self.store.append_audit(
                state,
                action="memory.upsert",
                actor=actor,
                detail={"customer_id": customer_id, "key": normalized_key},
            )
            return dict(record)

    def delete(self, customer_id: str, key: str, *, actor: str = "operator") -> bool:
        normalized_key = key.strip().lower()
        with self.store.locked() as state:
            bucket = state.setdefault("memories", {}).setdefault(customer_id, [])
            before = len(bucket)
            state["memories"][customer_id] = [
                item for item in bucket if item.get("key") != normalized_key
            ]
            deleted = len(state["memories"][customer_id]) != before
            if deleted:
                self.store.append_audit(
                    state,
                    action="memory.delete",
                    actor=actor,
                    detail={"customer_id": customer_id, "key": normalized_key},
                )
            return deleted

    def reset(self, customer_id: str | None = None, *, actor: str = "operator") -> int:
        with self.store.locked() as state:
            memories = state.setdefault("memories", {})
            if customer_id is None:
                count = sum(len(items) for items in memories.values())
                memories.clear()
                target = "*"
            else:
                count = len(memories.pop(customer_id, []))
                target = customer_id
            self.store.append_audit(
                state,
                action="memory.reset",
                actor=actor,
                detail={"customer_id": target, "deleted": count},
            )
            return count
