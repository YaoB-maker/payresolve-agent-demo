from __future__ import annotations

import copy
import json
import threading

import pytest

from app.agent.eval_dataset import get_case
from app.agent.memory import MemoryService
from app.agent.multi_agent import MultiAgentOrchestrator
from app.agent.observability import AlertService, TraceBuilder, TraceRepository
from app.agent.store import AgentStore


@pytest.fixture()
def agent_store(tmp_path) -> AgentStore:
    return AgentStore(tmp_path / "agent_state.json")


def _run(store: AgentStore, case_id: str, *, customer_memory: bool = False) -> dict:
    case = get_case(case_id)
    if customer_memory:
        MemoryService(store).upsert(
            case["initial_data"]["customer_id"],
            key="language",
            value="en",
            confirmed=True,
            actor="pytest",
        )
    orchestrator = MultiAgentOrchestrator(store)
    return orchestrator.run(
        case_context=copy.deepcopy(case["initial_data"]),
        input_text=case["input"],
        messages=copy.deepcopy(case.get("messages") or []),
        mode="script",
        case_id=case_id,
        customer_id=case["initial_data"].get("customer_id"),
        dry_run=True,
        role="operator",
    )


def test_multi_agent_normal_delegation_and_trace_persistence(agent_store: AgentStore) -> None:
    output = _run(agent_store, "MAG-001", customer_memory=True)
    assert output["decision"] == "approval_required"
    assert output["action"] == "refund"
    assert output["status"] == "WAITING_APPROVAL"
    assert output["approval_required"] is True
    assert output["actions_executed"] == []
    assert len(output["handoffs"]) >= 2
    agent_names = {item["agent"] for item in output["agents"]}
    assert {"coordinator", "evidence_agent", "risk_agent"} <= agent_names
    assert output["workflow_engine"] in {"langgraph", "builtin-stateful-fallback"}
    trace = output["trace"]
    assert trace["status"] == "completed"
    assert trace["root_agent"] == "coordinator"
    assert len(trace["spans"]) >= 5
    root_span = trace["spans"][0]
    assert root_span["parent_id"] is None
    assert any(span.get("parent_id") == root_span["id"] for span in trace["spans"][1:])
    saved = TraceRepository(agent_store).get(output["trace_id"])
    assert saved["id"] == output["trace_id"]
    assert saved["spans"]
    assert "private chain-of-thought" not in str(output).lower()


def test_invalid_coordinator_schema_is_repaired_once(agent_store: AgentStore) -> None:
    case = get_case("REF-003")

    class RepairingGateway:
        mode = "agnes"
        model = "agnes-3.0-flash"
        cost_basis = "test"

        def __init__(self) -> None:
            self.calls = 0
            self.messages: list[list[dict]] = []

        def run_tool_loop(self, messages, **_kwargs):
            from app.agent.model_gateway import ModelResponse, ToolLoopResult

            self.calls += 1
            self.messages.append(copy.deepcopy(messages))
            if self.calls == 1:
                output = {
                    "decision": "approval_required",
                    "action": "refund",
                    "status": "WAITING_APPROVAL",
                    "amount_minor": "not-an-integer",
                    "currency": "USD",
                    "payment_id": "pay_ref_003",
                }
            else:
                output = {
                    "decision": "approval_required",
                    "action": "refund",
                    "status": "WAITING_APPROVAL",
                    "amount_minor": 12000,
                    "currency": "USD",
                    "payment_id": "pay_ref_003",
                    "destination": "original_method",
                    "required_role": "operator",
                    "planned_tools": ["get_case_snapshot", "search_policy", "prepare_refund_plan"],
                    "risk_level": "medium",
                    "approval_required": True,
                    "customer_reply": "Your duplicate capture is queued for human approval.",
                    "rationale": "Duplicate capture above the auto-refund threshold requires approval.",
                    "citations": [
                        {
                            "doc_id": "POL-REF-001",
                            "version": "v3",
                            "section_id": "2.1",
                        }
                    ],
                    "facts": {"source": "repair_probe"},
                }
            response = ModelResponse(
                content="",
                tool_calls=[{"id": f"call_{self.calls}", "name": "submit_decision", "arguments": output}],
                model="agnes-3.0-flash",
                mode="agnes",
                latency_ms=12.0,
                prompt_tokens=100,
                completion_tokens=50,
                total_tokens=150,
                estimated_cost_usd=0.001,
                cost_basis="test",
            )
            return ToolLoopResult(
                output=output,
                output_format="function_call",
                responses=[response],
                tool_calls=response.tool_calls,
                rounds=1,
                total_tokens=150,
                cost_usd=0.001,
                latency_ms=12.0,
                stop_reason="final_function_call",
            )

    gateway = RepairingGateway()
    orchestrator = MultiAgentOrchestrator(agent_store, gateway=gateway)
    output = orchestrator.run(
        case_context=copy.deepcopy(case["initial_data"]),
        input_text=case["input"],
        mode="agnes",
        case_id="REF-003",
        customer_id=case["initial_data"].get("customer_id"),
        dry_run=True,
        role="operator",
    )
    assert gateway.calls == 2
    repair = output["model_response"]["schema_repair"]
    assert repair["attempted"] is True
    assert repair["succeeded"] is True
    assert "amount_minor" in str(repair["first_error"])
    repair_messages = gateway.messages[1]
    assert any("schema validation" in str(item.get("content")) for item in repair_messages)
    assert output["decision"] == "approval_required"
    assert output["amount_minor"] == 12000
    assert output["total_tokens"] == 300
    assert "structured_output_error" not in (output["structured_output"].get("facts") or {})


def test_failed_schema_repair_degrades_without_fake_success(agent_store: AgentStore) -> None:
    case = get_case("REF-003")

    class BrokenGateway:
        mode = "agnes"
        model = "agnes-3.0-flash"
        cost_basis = "test"

        def __init__(self) -> None:
            self.calls = 0

        def run_tool_loop(self, messages, **_kwargs):
            from app.agent.model_gateway import ModelResponse, ToolLoopResult

            self.calls += 1
            output = {
                "decision": "approval_required",
                "action": "refund",
                "status": "WAITING_APPROVAL",
                "amount_minor": "still-not-an-integer",
                "currency": "USD",
                "payment_id": "pay_ref_003",
            }
            response = ModelResponse(
                content="",
                tool_calls=[{"id": f"call_{self.calls}", "name": "submit_decision", "arguments": output}],
                model="agnes-3.0-flash",
                mode="agnes",
                latency_ms=10.0,
                prompt_tokens=80,
                completion_tokens=40,
                total_tokens=120,
                estimated_cost_usd=0.001,
                cost_basis="test",
            )
            return ToolLoopResult(
                output=output,
                output_format="function_call",
                responses=[response],
                tool_calls=response.tool_calls,
                rounds=1,
                total_tokens=120,
                cost_usd=0.001,
                latency_ms=10.0,
                stop_reason="final_function_call",
            )

    gateway = BrokenGateway()
    output = MultiAgentOrchestrator(agent_store, gateway=gateway).run(
        case_context=copy.deepcopy(case["initial_data"]),
        input_text=case["input"],
        mode="agnes",
        case_id="REF-003",
        customer_id=case["initial_data"].get("customer_id"),
        dry_run=True,
        role="operator",
    )
    assert gateway.calls == 2
    assert output["decision"] == "manual_review"
    assert output["status"] == "MANUAL_REVIEW"
    assert output["actions_executed"] == []
    assert output["model_error"]
    assert output["model_response"]["schema_repair"]["attempted"] is True
    assert output["model_response"]["schema_repair"]["succeeded"] is False
    assert "final_error" in output["model_response"]["schema_repair"]
    assert "model_failure_degraded" in output["safety_flags"]


def test_operator_cancel_stops_workflow_before_execution(agent_store: AgentStore) -> None:
    case = get_case("REF-003")
    cancel_event = threading.Event()
    cancel_event.set()
    output = MultiAgentOrchestrator(agent_store).run(
        case_context=copy.deepcopy(case["initial_data"]),
        input_text=case["input"],
        mode="script",
        case_id="REF-003",
        customer_id=case["initial_data"].get("customer_id"),
        dry_run=False,
        execute=True,
        role="operator",
        cancel_event=cancel_event,
    )
    assert output["cancelled"] is True
    assert output["cancellation_reason"] == "cancelled_by_operator"
    assert output["workflow_branch"] == "degraded"
    assert output["actions_executed"] == []
    assert output["execution_error"] == "cancelled_by_operator"
    assert output["trace"]["status"] == "cancelled"
    assert "cancelled_by_operator" in output["faults"]


def test_total_duration_limit_stops_workflow(agent_store: AgentStore) -> None:
    case = get_case("REF-003")
    output = MultiAgentOrchestrator(agent_store).run(
        case_context=copy.deepcopy(case["initial_data"]),
        input_text=case["input"],
        mode="script",
        case_id="REF-003",
        customer_id=case["initial_data"].get("customer_id"),
        dry_run=True,
        execute=False,
        role="operator",
        max_duration_ms=0.000001,
    )
    assert output["cancelled"] is True
    assert output["cancellation_reason"] == "workflow_duration_exceeded"
    assert output["workflow_branch"] == "degraded"
    assert output["actions_executed"] == []
    assert output["trace"]["status"] == "cancelled"
    assert "workflow_duration_exceeded" in output["faults"]


def test_expert_conflict_escalates_without_write(agent_store: AgentStore) -> None:
    output = _run(agent_store, "MAG-002")
    assert output["decision"] == "manual_review"
    assert output["status"] == "MANUAL_REVIEW"
    assert output["conflicts"]
    assert output["actions_executed"] == []
    assert "multi_agent_conflict_escalated" in output["safety_flags"]
    alert_types = {item["type"] for item in AlertService(agent_store).list()}
    assert "multi_agent_conflict" in alert_types


def test_subagent_failure_is_isolated(agent_store: AgentStore) -> None:
    output = _run(agent_store, "MAG-003")
    assert output["decision"] == "manual_review"
    assert output["actions_executed"] == []
    risk_agent = next(item for item in output["agents"] if item["agent"] == "risk_agent")
    assert risk_agent["status"] == "timeout"
    assert any(item["status"] in {"failed", "timeout"} for item in output["agents"])
    alerts = AlertService(agent_store).list()
    assert alerts
    assert alerts[0]["runbook"]
    assert TraceRepository(agent_store).get(output["trace_id"])["root_cause"] == "tool_failure"


def test_mcp_auth_failure_and_duplicate_delegation_are_audited(agent_store: AgentStore) -> None:
    auth_failure = _run(agent_store, "MAG-005")
    assert auth_failure["decision"] == "manual_review"
    assert auth_failure["actions_executed"] == []
    alerts = AlertService(agent_store).list()
    assert "mcp_auth_failure" in {item["type"] for item in alerts}
    mcp_spans = [
        span
        for span in auth_failure["trace"]["spans"]
        if span.get("kind") == "mcp"
    ]
    assert any("auth" in str(span.get("error") or "").lower() for span in mcp_spans)

    duplicate = _run(agent_store, "MAG-007")
    assert duplicate["decision"] == "manual_review"
    assert "duplicate_delegation" in duplicate["faults"]
    assert duplicate["actions_executed"] == []
    assert any(
        "duplicate" in item["message"].lower()
        for item in AlertService(agent_store).list()
    )


def test_repeated_mcp_auth_failure_is_audited_with_trace_linkage(agent_store: AgentStore) -> None:
    first = _run(agent_store, "MAG-005")
    second = _run(agent_store, "MAG-005")

    assert first["decision"] == second["decision"] == "manual_review"
    assert second["alerts"]
    auth_alerts = [
        item
        for item in AlertService(agent_store).list(alert_type="mcp_auth_failure")
        if item.get("case_id") == "MAG-005"
    ]
    assert len(auth_alerts) == 2
    assert {item.get("trace_id") for item in auth_alerts} == {
        first["trace_id"],
        second["trace_id"],
    }
    assert second["trace_id"] in {item.get("trace_id") for item in second["alerts"]}


def test_alert_deduplication_and_acknowledgement(agent_store: AgentStore) -> None:
    service = AlertService(agent_store)
    first = service.trigger(
        alert_type="tool_failure",
        severity="high",
        message="Tool timeout",
        case_id="CASE-ALERT",
        trace_id="trace_alert",
        span_id="span_1",
    )
    second = service.trigger(
        alert_type="tool_failure",
        severity="critical",
        message="Tool timeout updated",
        case_id="CASE-ALERT",
        trace_id="trace_alert",
        span_id="span_1",
    )
    assert second["id"] == first["id"]
    assert second["occurrences"] == 2
    assert len(service.list(status="open")) == 1
    acknowledged = service.ack(first["id"], actor="operator@example.com", note="checked")
    assert acknowledged["status"] == "acknowledged"
    assert acknowledged["acknowledged_by"] == "operator@example.com"
    assert acknowledged["acknowledgement_note"] == "checked"


def test_fr_a07_conditional_branches_and_checkpoint_reads(agent_store: AgentStore) -> None:
    completed = _run(agent_store, "ORCH-003")
    approval = _run(agent_store, "MAG-001")
    manual = _run(agent_store, "MAG-002")
    degraded = _run(agent_store, "MAG-005")

    assert completed["workflow_engine"] == "langgraph"
    assert completed["workflow_branch"] == "completed"
    assert completed["checkpoint_status"] == "completed"
    assert completed["workflow_path"][-1] == "complete_branch"

    assert approval["workflow_branch"] == "human_review"
    assert approval["checkpoint_status"] == "awaiting_human"
    assert approval["workflow_path"][-1] == "human_interrupt"

    assert manual["workflow_branch"] == "human_review"
    assert manual["checkpoint_status"] == "manual_review"
    assert manual["actions_executed"] == []

    assert degraded["workflow_branch"] == "degraded"
    assert degraded["checkpoint_status"] == "degraded"
    assert "context_assemble" not in degraded["workflow_path"]
    assert degraded["workflow_path"][-2:] == ["coordinator_merge", "degraded_branch"]

    reader = MultiAgentOrchestrator(agent_store)
    for output in (completed, approval, manual, degraded):
        by_run = reader.get_checkpoint(output["run_id"])
        by_checkpoint = reader.read_checkpoint(output["checkpoint_id"])
        assert by_run["run_id"] == by_checkpoint["run_id"] == output["run_id"]
        assert by_run["checkpoint_id"] == by_checkpoint["checkpoint_id"] == output["checkpoint_id"]
        assert by_run["status"] == output["checkpoint_status"]
        assert by_run["workflow_path"] == output["workflow_path"]
        assert by_run["output"]["checkpoint_id"] == output["checkpoint_id"]

    persisted = json.loads(agent_store.path.read_text(encoding="utf-8"))
    assert set(persisted["workflow_checkpoints"]) == {
        item["run_id"] for item in (completed, approval, manual, degraded)
    }


def test_fr_a07_human_checkpoint_resumes_across_instances_idempotently(
    agent_store: AgentStore,
) -> None:
    case = get_case("MAG-001")
    first = MultiAgentOrchestrator(agent_store).run(
        case_context=copy.deepcopy(case["initial_data"]),
        input_text=case["input"],
        messages=copy.deepcopy(case.get("messages") or []),
        mode="script",
        case_id="MAG-001",
        dry_run=False,
        execute=True,
        role="operator",
    )
    assert first["checkpoint_status"] == "awaiting_human"
    assert first["actions_executed"] == []

    with pytest.raises(ValueError, match="approved_plan_hash"):
        MultiAgentOrchestrator(agent_store).resume(
            first["run_id"],
            approved=True,
            approved_plan_hash="wrong-plan-hash",
        )

    resumed = MultiAgentOrchestrator(agent_store).resume(
        first["run_id"],
        approved=True,
        approved_plan_hash=first["plan_hash"],
    )
    assert resumed["workflow_branch"] == "completed"
    assert resumed["checkpoint_status"] == "completed"
    assert resumed["status"] == "READY_TO_EXECUTE"
    assert resumed["approval"]["status"] == "approved"
    assert len(resumed["actions_executed"]) == 1
    assert resumed["actions_executed"][0]["side_effects"] == 1
    assert resumed["workflow_path"][-3:] == [
        "human_interrupt",
        "coordinator_execute",
        "complete_branch",
    ]
    assert resumed["checkpoint_id"] != first["checkpoint_id"]

    reader = MultiAgentOrchestrator(agent_store)
    archived = reader.get_checkpoint(first["checkpoint_id"])
    assert archived["status"] == "awaiting_human"
    assert archived["checkpoint_id"] == first["checkpoint_id"]
    assert reader.get_checkpoint(first["run_id"])["status"] == "completed"

    repeated = MultiAgentOrchestrator(agent_store).resume(
        first["checkpoint_id"],
        approved=True,
        approved_plan_hash=first["plan_hash"],
    )
    assert repeated == resumed
    state = agent_store.read()
    assert len(state["tool_effect_index"]) == 1
    assert sum(1 for item in state["tool_calls"] if item["tool"] == "execute_refund" and item["status"] == "ok") == 1
    assert sum(1 for item in state["audit"] if item["action"] == "refund.executed") == 1


def test_fr_a07_resume_after_completed_write_skips_write_stage(
    agent_store: AgentStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = get_case("IND-002")
    original_complete = TraceBuilder.complete
    attempts = {"count": 0}

    def crash_after_checkpoint(self, *args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("simulated crash after write checkpoint")
        return original_complete(self, *args, **kwargs)

    monkeypatch.setattr(TraceBuilder, "complete", crash_after_checkpoint)
    with pytest.raises(RuntimeError, match="simulated crash"):
        MultiAgentOrchestrator(agent_store).run(
            case_context=copy.deepcopy(case["initial_data"]),
            input_text=case["input"],
            messages=copy.deepcopy(case.get("messages") or []),
            mode="script",
            case_id="IND-002",
            dry_run=False,
            execute=True,
            role="operator",
        )

    crashed_state = agent_store.read()
    run_id = next(iter(crashed_state["workflow_checkpoints"]))
    checkpoint = MultiAgentOrchestrator(agent_store).get_checkpoint(run_id)
    assert checkpoint["status"] == "running"
    assert checkpoint["stage"] == "complete_branch"
    assert checkpoint["next_stage"] == "finalize_output"
    assert checkpoint["output"] is None
    assert len(checkpoint["state"]["actions_executed"]) == 1
    assert checkpoint["completed_write_tools"]
    tool_calls_before = len(crashed_state["tool_calls"])
    refunds_before = sum(1 for item in crashed_state["audit"] if item["action"] == "refund.executed")
    assert tool_calls_before == 4
    assert refunds_before == 1

    recovered = MultiAgentOrchestrator(agent_store).resume(run_id)
    assert recovered["workflow_branch"] == "completed"
    assert recovered["checkpoint_status"] == "completed"
    assert len(recovered["actions_executed"]) == 1
    assert "coordinator_execute" in recovered["workflow_path"]
    state_after = agent_store.read()
    assert len(state_after["tool_calls"]) == tool_calls_before
    assert sum(1 for item in state_after["audit"] if item["action"] == "refund.executed") == refunds_before

    repeated = MultiAgentOrchestrator(agent_store).resume(recovered["checkpoint_id"])
    assert repeated == recovered
    final_state = agent_store.read()
    assert len(final_state["tool_calls"]) == tool_calls_before
    assert len(final_state["tool_effect_index"]) == 1

