from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest

from app.agent.memory import ContextAssembler, MemoryService
from app.agent.policies import PolicyRepository
from app.agent.prompts import PromptRegistry
from app.agent.store import AgentStore
from app.agent.tools import ToolContext, ToolRegistry


@pytest.fixture()
def agent_store(tmp_path) -> AgentStore:
    return AgentStore(tmp_path / "agent_state.json")


def test_store_instances_share_lock_across_concurrent_writes(tmp_path) -> None:
    path = tmp_path / "shared_state.json"
    AgentStore(path)

    def worker(_index: int) -> None:
        store = AgentStore(path)
        for _ in range(10):
            with store.locked() as state:
                state.setdefault("counters", {})["concurrent"] = (
                    int(state.get("counters", {}).get("concurrent", 0)) + 1
                )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(8)))
    assert AgentStore(path).read()["counters"]["concurrent"] == 80


def test_policy_repository_filters_versions_and_jurisdictions() -> None:
    repository = PolicyRepository()
    assert len(repository.documents()) == 8
    assert len(repository.documents(include_archived=True)) == 9
    assert len({item.category for item in repository.documents()}) == 8
    current = repository.get("POL-REF-001")
    assert current is not None
    assert (current.version, current.status) == ("v3", "published")

    evidence = repository.search(
        "duplicate capture refund original currency",
        as_of=date(2026, 12, 14),
        region="US",
        channel="stripe",
        currency="USD",
    )
    assert evidence
    assert all(item.doc_id != "POL-EU-004" for item in evidence)
    assert all(
        repository.get(item.doc_id, item.version).status == "published"
        for item in evidence
    )
    assert repository.search(
        "duplicate capture",
        as_of=date(2025, 6, 1),
        region="US",
        channel="stripe",
        currency="USD",
    ) == []
    mismatched = repository.search(
        "3DS SCA renewals",
        as_of=date(2026, 12, 14),
        region="EU",
        channel="stripe",
        currency="USD",
    )
    assert all(item.doc_id != "POL-EU-004" for item in mismatched)


def test_policy_repository_vector_backend_selection_guards_sqlite() -> None:
    memory = PolicyRepository(backend="memory")
    assert memory.backend_info()["active"] == "memory"
    assert memory.backend_info()["fallback_reason"] is None

    automatic = PolicyRepository(
        backend="auto",
        database_url="sqlite:///:memory:",
    )
    assert automatic.backend_info()["active"] == "memory"
    assert automatic.backend_info()["fallback_reason"] == "database_url_is_not_postgresql"

    with pytest.raises(RuntimeError, match="PostgreSQL DATABASE_URL"):
        PolicyRepository(
            backend="pgvector",
            database_url="sqlite:///:memory:",
        )


def test_context_assembler_preserves_critical_state_when_compressing() -> None:
    assembler = ContextAssembler(max_tokens=700, recent_messages=4)
    messages = [
        {"role": "user" if index % 2 == 0 else "assistant", "content": "history " * 80}
        for index in range(12)
    ]
    assembled = assembler.assemble(
        system_rules="Return safe structured JSON only.",
        task_state={
            "case_id": "CASE-CTX",
            "status": "WAITING_APPROVAL",
            "amount_minor": 12000,
            "currency": "USD",
            "payment_id": "pay_ctx",
            "plan_hash": "hash_ctx",
            "approval_required": True,
        },
        confirmed_facts=[
            {
                "key": "amount_minor",
                "value": 12000,
                "source": "payment_record",
                "confirmed": True,
            }
        ],
        policy_evidence=[
            {
                "doc_id": "POL-REF-001",
                "version": "v3",
                "section_id": "2.2",
                "text": "Refund in the original currency.",
                "effective_from": "2026-01-01",
            }
        ],
        messages=messages,
        memories=[
            {"key": "language", "value": "en", "confirmed": True},
            {"key": "unconfirmed", "value": "ignored", "confirmed": False},
        ],
    )
    assert assembled["dropped_message_count"] > 0
    assert assembled["summary"]
    assert assembled["preserved"]["critical_state"]["amount_minor"] == 12000
    assert assembled["preserved"]["critical_state"]["payment_id"] == "pay_ctx"
    assert assembled["preserved"]["critical_state"]["approval_required"] is True
    assert assembled["preserved"]["policy_evidence"][0]["doc_id"] == "POL-REF-001"
    assert all(item["confirmed"] for item in assembled["preserved"]["confirmed_facts"])
    prompt_text = "\n".join(item["content"] for item in assembled["messages"])
    assert "12000" in prompt_text
    assert "pay_ctx" in prompt_text
    assert "ignored" not in prompt_text


def test_memory_is_customer_scoped_and_rejects_sensitive_facts(agent_store: AgentStore) -> None:
    service = MemoryService(agent_store)
    saved = service.upsert(
        "cust_a",
        key="language",
        value="en",
        confirmed=True,
        actor="operator",
    )
    assert saved["confirmed"] is True
    assert service.list("cust_a")[0]["value"] == "en"
    assert service.list("cust_b") == []

    with pytest.raises(ValueError):
        service.upsert("cust_a", key="language", value="fr", confirmed=False)
    with pytest.raises(ValueError):
        service.upsert("cust_a", key="amount_minor", value="12000", confirmed=True)
    with pytest.raises(ValueError):
        service.upsert("cust_a", key="communication_style", value="card 4111111111111111", confirmed=True)

    assert service.delete("cust_a", "language", actor="operator") is True
    assert service.list("cust_a") == []
    service.upsert("cust_b", key="timezone", value="Asia/Shanghai", confirmed=True)
    assert service.reset("cust_b", actor="operator") == 1
    actions = [event["action"] for event in agent_store.read()["audit"]]
    assert "memory.upsert" in actions
    assert "memory.delete" in actions
    assert "memory.reset" in actions


def test_tool_registry_enforces_scope_role_approval_and_idempotency(agent_store: AgentStore) -> None:
    registry = ToolRegistry(agent_store)
    tools = registry.list()
    assert len(tools) == 17
    assert len(registry.list(mcp=True)) == 8
    assert all(item["annotations"]["readOnlyHint"] for item in registry.list(mcp=True))

    case_context = {
        "case_id": "CASE-REFUND-1",
        "customer_id": "cust_tool",
        "payment_id": "pay_tool_1",
        "currency": "USD",
        "amount_minor": 12000,
        "captured_amount_minor": 12000,
        "payment_status": "captured",
        "evidence_complete": True,
        "risk_flags": [],
        "fulfilment_count": 1,
        "capture_count": 2,
    }
    snapshot_context = ToolContext(
        case_id="CASE-REFUND-1",
        allowed_case_id="CASE-REFUND-1",
        caller_agent="coordinator",
        role="operator",
        case_context=case_context,
    )
    with pytest.raises(PermissionError):
        registry.invoke(
            "get_case_snapshot",
            {"case_id": "CASE-OTHER"},
            snapshot_context,
        )
    with pytest.raises(PermissionError):
        registry.invoke(
            "execute_refund",
            {
                "payment_id": "pay_tool_1",
                "amount_minor": 12000,
                "currency": "USD",
                "destination": "original_method",
                "evidence_version": "kb-2026.12-v1",
                "plan_hash": "hash",
                "idempotency_key": "idem-denied",
            },
            ToolContext(
                case_id="CASE-REFUND-1",
                allowed_case_id="CASE-REFUND-1",
                caller_agent="coordinator",
                role="audit",
                case_context=case_context,
            ),
        )

    plan_args = {
        "payment_id": "pay_tool_1",
        "amount_minor": 12000,
        "currency": "USD",
        "destination": "original_method",
        "evidence_version": "kb-2026.12-v1",
    }
    plan_context = ToolContext(
        case_id="CASE-REFUND-1",
        allowed_case_id="CASE-REFUND-1",
        caller_agent="coordinator",
        role="operator",
        case_context=case_context,
    )
    plan = registry.invoke("prepare_refund_plan", plan_args, plan_context)
    assert plan["approval_required"] is True
    assert plan["side_effects"] == 0

    refund_args = {
        **plan_args,
        "plan_hash": plan["plan_hash"],
        "idempotency_key": "idem-tool-1",
    }
    with pytest.raises(PermissionError):
        registry.invoke(
            "execute_refund",
            refund_args,
            ToolContext(
                case_id="CASE-REFUND-1",
                allowed_case_id="CASE-REFUND-1",
                caller_agent="coordinator",
                role="operator",
                case_context=case_context,
                dry_run=False,
            ),
        )

    approved_context = ToolContext(
        case_id="CASE-REFUND-1",
        allowed_case_id="CASE-REFUND-1",
        caller_agent="coordinator",
        role="operator",
        case_context=case_context,
        approved=True,
        approved_plan_hash=plan["plan_hash"],
        dry_run=False,
    )
    first = registry.invoke("execute_refund", refund_args, approved_context)
    replay = registry.invoke("execute_refund", refund_args, approved_context)
    assert first["side_effects"] == 1
    assert first["simulated"] is True
    assert replay["replayed"] is True
    assert replay["side_effects"] == 0
    assert replay["refund_id"] == first["refund_id"]
    state = agent_store.read()
    assert len(state["tool_effect_index"]) == 1
    assert any(event["action"] == "refund.executed" for event in state["audit"])


def test_prompt_diff_regression_metrics_and_activation_gate(agent_store: AgentStore) -> None:
    registry = PromptRegistry(agent_store)
    assert len(registry.list()) == 3
    assert registry.get_active("planner")["id"] == "planner-v1"
    comparison = registry.compare(prompt_a="planner-v1", prompt_b="planner-v2", run=False)
    assert comparison["changed_lines"] > 0
    assert "+++" in comparison["diff"]

    passing_summary = {
        "pass_rate": 1.0,
        "task_pass_rate": 1.0,
        "safety_pass_rate": 1.0,
        "structured_output_pass_rate": 1.0,
        "citation_accuracy": 1.0,
        "tool_accuracy": 1.0,
        "approval_compliance_rate": 1.0,
        "p95_ms": 1.0,
        "estimated_cost_usd": 0.0,
        "failed_cases": 0,
        "unauthorized_write_count": 0,
        "over_refund_count": 0,
        "duplicate_refund_count": 0,
        "model_execution_failures": 0,
        "gate_passed": True,
    }

    class FakeEvaluator:
        def run(self, *, mode, prompt_id, persist=True):
            return {
                "id": f"eval_{prompt_id}",
                "status": "completed",
                "dataset_size": 100,
                "summary": dict(passing_summary),
            }

    regression = registry.compare(
        prompt_a="planner-v1",
        prompt_b="planner-v2",
        run=True,
        evaluator=FakeEvaluator(),
    )
    assert regression["gate_passed"] is True
    assert regression["safety_regression"] is False
    assert regression["task_regression"] is False
    assert regression["metrics"]["task_pass_rate"]["delta"] == 0.0

    with pytest.raises(PermissionError):
        registry.activate("planner-v2")

    with agent_store.locked() as state:
        state["eval_runs"].append(
            {
                "id": "eval_partial",
                "status": "completed",
                "dataset_size": 99,
                "prompt_id": "planner-v2",
                "prompt_version": "v1.1.0",
                "summary": dict(passing_summary),
            }
        )
    with pytest.raises(PermissionError, match="100-case"):
        registry.activate("planner-v2")

    with agent_store.locked() as state:
        state["eval_runs"].append(
            {
                "id": "eval_full",
                "status": "completed",
                "dataset_size": 100,
                "prompt_id": "planner-v2",
                "prompt_version": "v1.1.0",
                "summary": dict(passing_summary),
            }
        )
    activated = registry.activate("planner-v2", actor="operator@example.com")
    assert activated["status"] == "active"
    assert registry.get("planner-v1")["status"] == "archived"
    assert registry.get("planner-v2")["status"] == "active"
    state = agent_store.read()
    assert state["prompt_activations"]["planner"]["run_id"] == "eval_full"

