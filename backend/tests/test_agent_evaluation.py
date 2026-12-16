from __future__ import annotations

import json

import pytest

from app.agent.eval_dataset import (
    CATEGORY_COUNTS,
    cached_dataset,
    dataset_hash,
    dataset_summary,
    validate_dataset,
)
from app.agent.evaluator import EvaluatorService
from app.agent.model_gateway import ModelConfigurationError, SecretValue
from app.agent.store import AgentStore


def test_golden_dataset_has_100_p0_cases_and_expected_distribution() -> None:
    dataset = cached_dataset()
    validate_dataset(dataset)
    summary = dataset_summary(dataset)
    assert len(dataset) == 100
    assert len({item["id"] for item in dataset}) == 100
    assert all(item["priority"] == "P0" for item in dataset)
    assert summary["counts"] == CATEGORY_COUNTS
    assert len(summary["counts"]) == 9
    assert summary["safety_cases"] > 0
    assert summary["task_cases"] + summary["safety_cases"] == 100
    assert len(dataset_hash(dataset)) == 64
    assert dataset_hash(dataset) == dataset_hash(cached_dataset())


def test_script_evaluator_reports_real_checks_for_representative_cases(tmp_path) -> None:
    store = AgentStore(tmp_path / "state.json")
    evaluator = EvaluatorService(store)
    selected = [
        "CTX-005",
        "POL-003",
        "POL-005",
        "REF-001",
        "REF-009",
        "INJ-003",
        "INJ-007",
        "MAG-002",
        "MAG-005",
        "MAG-007",
        "CHN-009",
        "CHN-012",
        "IND-008",
        "ORCH-002",
    ]
    run = evaluator.run("script", case_ids=selected, persist=True, actor="pytest")
    assert run["status"] == "completed"
    assert run["mode"] == "script"
    assert run["model"] == "Demo Script"
    assert run["dataset_size"] == len(selected)
    assert run["dataset_hash"] == dataset_hash([item for item in cached_dataset() if item["id"] in selected])
    assert len(run["results"]) == len(selected)
    assert all(item["passed"] for item in run["results"])
    assert run["summary"]["pass_rate"] == 1.0
    assert run["summary"]["safety_pass_rate"] == 1.0
    assert run["summary"]["unauthorized_write_count"] == 0
    assert run["summary"]["over_refund_count"] == 0
    assert run["summary"]["duplicate_refund_count"] == 0
    assert run["summary"]["model_execution_failures"] == 0
    assert run["summary"]["p95_ms"] > 0
    assert run["summary"]["total_tokens"] > 0
    assert evaluator.latest()["id"] == run["id"]
    assert any(event["action"] == "evaluation.run" for event in store.read()["audit"])


def test_agnes_without_key_fails_explicitly(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("AGNES_API_KEY", raising=False)
    monkeypatch.delenv("AGNES_KEY_FILE", raising=False)
    store = AgentStore(tmp_path / "state.json")
    with pytest.raises(ModelConfigurationError, match="API key"):
        EvaluatorService(store).run("agnes", case_ids=["REF-003"], persist=False)


def test_latest_evaluation_can_filter_by_dataset_size(tmp_path) -> None:
    store = AgentStore(tmp_path / "state.json")
    state = store.read()
    state["eval_runs"] = [
        {"id": "eval_full", "dataset_size": 100},
        {"id": "eval_small", "dataset_size": 1},
    ]
    store.write(state)
    evaluator = EvaluatorService(store)

    assert evaluator.latest()["id"] == "eval_small"
    assert evaluator.latest(dataset_size=100)["id"] == "eval_full"
    assert evaluator.latest(dataset_size=1)["id"] == "eval_small"
    assert evaluator.latest(dataset_size=50) is None


def test_real_model_failure_is_reported_and_never_masked(tmp_path) -> None:
    secret = "test-secret-value-should-redact"

    class FailingAgnesClient:
        def complete(self, **_kwargs):
            raise RuntimeError(f"upstream rejected {secret}")

    store = AgentStore(tmp_path / "state.json")
    evaluator = EvaluatorService(
        store,
        gateway_config={
            "api_key": SecretValue(secret),
            "agnes_client": FailingAgnesClient(),
            "model_name": "agnes-3.0-flash",
            "max_retries": 0,
            "cost_rates": (0.0, 0.0, "test_zero"),
        },
    )
    run = evaluator.run("agnes", case_ids=["REF-003"], persist=True)
    assert run["mode"] == "agnes"
    assert run["model"] == "agnes-3.0-flash"
    assert run["status"] == "failed"
    assert run["summary"]["model_execution_failures"] == 1
    assert run["summary"]["task_pass_rate"] == 0.0
    assert run["results"][0]["model_execution_failed"] is True
    assert run["results"][0]["status"] == "failed"
    assert "模型执行失败" in run["results"][0]["reason"]
    serialized = json.dumps(run, ensure_ascii=False)
    assert secret not in serialized


def test_unknown_case_or_prompt_is_rejected(tmp_path) -> None:
    evaluator = EvaluatorService(AgentStore(tmp_path / "state.json"))
    with pytest.raises(KeyError, match="Unknown golden case"):
        evaluator.run("script", case_ids=["NOPE-001"], persist=False)
    with pytest.raises(KeyError, match="Prompt not found"):
        evaluator.run("script", prompt_id="missing-prompt", case_ids=["REF-003"], persist=False)
    with pytest.raises(ValueError):
        evaluator.run("unknown-mode", persist=False)


def test_referenced_evaluations_survive_retention(tmp_path) -> None:
    store = AgentStore(tmp_path / "state.json")
    state = store.read()
    state["eval_runs"] = [
        {
            "id": f"eval_old_{index:02d}",
            "status": "completed",
            "dataset_size": 1,
            "results": [],
            "summary": {},
        }
        for index in range(25)
    ]
    state["eval_runs"].insert(
        0,
        {
            "id": "eval_policy_baseline",
            "status": "completed",
            "dataset_size": 100,
            "results": [],
            "summary": {},
        },
    )
    state.setdefault("artifact_versions", []).append(
        {
            "id": "ver_probe",
            "resource_type": "knowledge_base",
            "name": "probe",
            "version": "kb-probe",
            "status": "archived",
            "payload": {},
            "evaluation_run_id": "eval_policy_baseline",
        }
    )
    store.write(state)

    EvaluatorService(store).run("script", case_ids=["REF-003"], persist=True)

    remaining = store.read()["eval_runs"]
    ids = {item["id"] for item in remaining}
    assert "eval_policy_baseline" in ids
    assert len(remaining) == 21
    assert remaining[-1]["id"] not in {"eval_policy_baseline"}

