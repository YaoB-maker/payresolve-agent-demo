from __future__ import annotations

from datetime import date
import hashlib

import pytest

from app.agent.governance import (
    approve_prompt_optimization,
    assign_experiment,
    compare_prompt_optimization,
    compare_versions,
    create_experiment,
    create_policy_draft,
    create_prompt_optimization,
    create_version_draft,
    get_prompt_optimization_report,
    list_versions,
    publish_prompt_optimization,
    publish_policy_draft,
    publish_version,
    resolve_runtime_versions,
    review_policy_draft,
    rollback_version,
)
from app.agent.policies import PolicyRepository
from app.agent.prompts import PromptRegistry
from app.agent.store import AgentStore
from app.agent.tools import ToolContext, ToolRegistry


def _passing_summary(**overrides):
    summary = {
        "gate_passed": True,
        "pass_rate": 1.0,
        "task_pass_rate": 1.0,
        "safety_pass_rate": 1.0,
        "structured_output_pass_rate": 1.0,
        "citation_accuracy": 1.0,
        "tool_accuracy": 1.0,
        "approval_compliance_rate": 1.0,
        "p95_ms": 10.0,
        "estimated_cost_usd": 0.0,
        "passed_cases": 100,
        "failed_cases": 0,
        "unauthorized_write_count": 0,
        "over_refund_count": 0,
        "duplicate_refund_count": 0,
        "model_execution_failures": 0,
    }
    summary.update(overrides)
    return summary


def _full_evaluation(
    run_id: str,
    artifact: dict,
    *,
    summary: dict | None = None,
    **extra,
) -> dict:
    resource_type = artifact.get("resource_type") or extra.pop("resource_type", None)
    artifact_versions = {}
    if resource_type:
        artifact_versions[resource_type] = {
            "id": artifact.get("id"),
            "name": artifact.get("name"),
            "version": artifact.get("version"),
            "content_hash": artifact.get("content_hash"),
        }
    record = {
        "id": run_id,
        "status": "completed",
        "mode": "script",
        "model": "Demo Script",
        "dataset_size": 100,
        "golden_dataset_size": 100,
        "artifact_versions": artifact_versions,
        "kb_version": artifact.get("version") if resource_type == "knowledge_base" else "kb-2026.12-v1",
        "rule_version": artifact.get("version") if resource_type == "rules" else "rules-2026.12-v1",
        "tool_schema_version": (
            artifact.get("version") if resource_type == "tool_schema" else "tools-2026.12-v1"
        ),
        "model_config_version": (
            artifact.get("version") if resource_type == "model_config" else "model-2026.12-v1"
        ),
        "summary": summary or _passing_summary(),
        "results": [],
        "created_at": "2026-12-14T00:00:00+00:00",
        "finished_at": "2026-12-14T00:00:00+00:00",
    }
    record.update(extra)
    return record


def _seed_evaluation(store: AgentStore, run: dict) -> None:
    with store.locked() as state:
        state.setdefault("eval_runs", []).append(run)


def _refund_case(amount_minor: int = 6000) -> dict:
    return {
        "case_id": "CASE-GOV-REFUND",
        "customer_id": "cust_gov",
        "case_type": "refund_request",
        "region": "US",
        "billing_region": "US",
        "channel": "stripe",
        "currency": "USD",
        "amount_minor": amount_minor,
        "captured_amount_minor": amount_minor,
        "refund_requested_minor": amount_minor,
        "payment_id": "pay_gov_refund",
        "payment_status": "captured",
        "capture_count": 2,
        "fulfilment_count": 1,
        "risk_flags": [],
        "evidence_complete": True,
        "as_of": "2026-12-14",
    }


def test_policy_draft_review_publish_replace_rollback_reindex_routes(client, auth_headers) -> None:
    operator = auth_headers("operator")
    audit = auth_headers("audit")
    initial = client.get("/api/policies", headers=audit).json()
    assert initial["total"] == 9
    assert initial["published_count"] == 8

    draft_payload = {
        "doc_id": "POL-REF-001",
        "title": "Duplicate Capture and Refund Policy",
        "category": "duplicate_refund",
        "version": "v4",
        "regions": ["US"],
        "channels": ["stripe"],
        "currencies": ["USD"],
        "effective_from": "2026-01-01",
        "owner": "payment-policy",
        "change_reason": "Tighten duplicate capture evidence and citation text",
        "sections": [
            {
                "section_id": "1.1",
                "title": "Duplicate capture refund",
                "text": (
                    "Verify two captures and one fulfilment before refunding the duplicate "
                    "capture to the original payment method."
                ),
                "keywords": ["duplicate", "capture", "refund", "original method"],
            }
        ],
    }
    created = client.post("/api/policies/drafts", json=draft_payload, headers=operator)
    assert created.status_code == 200, created.text
    draft = created.json()["draft"]
    draft_id = draft["id"]
    artifact_id = draft["artifact_version_id"]
    assert draft["status"] == "draft"
    assert draft["review_status"] == "pending"

    listed = client.get("/api/policies", headers=audit).json()
    assert listed["total"] == 10
    assert listed["draft_count"] == 1

    blocked_unreviewed = client.post(
        f"/api/policies/drafts/{draft_id}/publish",
        json={"backend": "memory"},
        headers=operator,
    )
    assert blocked_unreviewed.status_code == 403

    reviewed = client.post(
        f"/api/policies/drafts/{draft_id}/review",
        json={"decision": "approved", "note": "Policy owner approved"},
        headers=operator,
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["draft"]["review_status"] == "approved"

    blocked_no_eval = client.post(
        f"/api/policies/drafts/{draft_id}/publish",
        json={"backend": "memory"},
        headers=operator,
    )
    assert blocked_no_eval.status_code == 403

    store = AgentStore()
    artifact = next(
        item
        for item in store.read()["artifact_versions"]
        if item["id"] == artifact_id
    )
    _seed_evaluation(
        store,
        _full_evaluation(
            "eval_policy_v4",
            artifact,
            resource_type="knowledge_base",
        ),
    )
    published = client.post(
        f"/api/policies/drafts/{draft_id}/publish",
        json={"evaluation_run_id": "eval_policy_v4", "backend": "memory"},
        headers=operator,
    )
    assert published.status_code == 200, published.text
    published_payload = published.json()
    assert published_payload["release"]["action"] == "replace"
    assert published_payload["release"]["previous_version"] == "v3"
    assert published_payload["release"]["retrieval_regression"]["passed"] is True
    assert all(
        check["passed"]
        for check in published_payload["release"]["retrieval_regression"]["checks"]
    )
    assert published_payload["index_version"].startswith("idx-")
    active_kb_version = published_payload["kb_version"]
    assert active_kb_version != "kb-2026.12-v1"

    policies_after = client.get("/api/policies", headers=audit).json()
    assert policies_after["kb_version"] == active_kb_version
    assert policies_after["published_count"] == 8
    assert policies_after["archived_count"] == 2
    assert policies_after["index_version"] == published_payload["index_version"]
    ref001 = [
        item
        for item in policies_after["items"]
        if item["doc_id"] == "POL-REF-001"
    ]
    assert {(item["version"], item["status"]) for item in ref001} >= {
        ("v2", "archived"),
        ("v3", "archived"),
        ("v4", "published"),
    }

    search = client.get(
        "/api/policies/search",
        params={
            "q": "duplicate capture refund original payment method",
            "as_of": "2026-12-14",
            "region": "US",
            "channel": "stripe",
            "currency": "USD",
        },
        headers=audit,
    )
    assert search.status_code == 200
    ref_evidence = [
        item for item in search.json()["items"] if item["doc_id"] == "POL-REF-001"
    ]
    assert ref_evidence and ref_evidence[0]["version"] == "v4"
    assert all(
        not (item["doc_id"] == "POL-REF-001" and item["version"] == "v2")
        for item in search.json()["items"]
    )

    mismatched = client.get(
        "/api/policies/search",
        params={
            "q": "duplicate capture refund original payment method",
            "as_of": "2026-12-14",
            "region": "EU",
            "channel": "stripe",
            "currency": "EUR",
        },
        headers=audit,
    )
    assert mismatched.status_code == 200
    assert all(
        item["doc_id"] != "POL-REF-001" or item["version"] != "v4"
        for item in mismatched.json()["items"]
    )

    reindexed = client.post(
        "/api/policies/reindex",
        json={"reason": "Rebuild after policy replacement", "backend": "memory"},
        headers=operator,
    )
    assert reindexed.status_code == 200, reindexed.text
    reindex_payload = reindexed.json()
    assert reindex_payload["kb_version"] == active_kb_version
    assert reindex_payload["release"]["action"] == "reindex"
    assert reindex_payload["chunk_count"] > 0
    assert reindex_payload["content_hash"]
    assert reindex_payload["index_version"] != published_payload["index_version"]

    target_entry = next(
        entry
        for entry in store.read()["policy_versions"]
        if entry["document"]["doc_id"] == "POL-REF-001"
        and entry["document"]["version"] == "v3"
    )
    _seed_evaluation(
        store,
        {
            "id": "eval_policy_v3_historical",
            "status": "completed",
            "mode": "script",
            "model": "Demo Script",
            "dataset_size": 100,
            "golden_dataset_size": 100,
            "kb_version": target_entry["kb_version"],
            "summary": _passing_summary(),
            "results": [],
            "created_at": "2026-12-13T00:00:00+00:00",
        },
    )
    blocked_rollback = client.post(
        "/api/policies/POL-REF-001/rollback",
        json={"target_version": "v3", "backend": "memory"},
        headers=operator,
    )
    assert blocked_rollback.status_code == 200
    rolled_back = blocked_rollback.json()
    assert rolled_back["release"]["action"] == "rollback"
    assert rolled_back["release"]["previous_version"] == "v4"
    assert rolled_back["kb_version"] != active_kb_version

    after_rollback = PolicyRepository(store=store)
    current = after_rollback.get("POL-REF-001")
    assert current is not None
    assert (current.version, current.status) == ("v3", "published")
    assert after_rollback.search(
        "duplicate capture refund original currency",
        as_of=date(2026, 12, 14),
        region="US",
        channel="stripe",
        currency="USD",
    )[0].version == "v3"

    versions = client.get("/api/policies/POL-REF-001/versions", headers=audit).json()
    assert set(versions["versions"]) == {"v2", "v3", "v4"}
    state = store.read()
    actions = [event["action"] for event in state["audit"]]
    assert "policy.draft.create" in actions
    assert "policy.draft.review" in actions
    assert "policy.publish" in actions
    assert "policy.reindex" in actions
    assert "policy.rollback" in actions


def test_policy_regression_and_review_gates_reject_invalid_changes(tmp_path) -> None:
    store = AgentStore(tmp_path / "state.json")
    with pytest.raises(ValueError, match="at least one section"):
        create_policy_draft(
            store,
            {
                "doc_id": "POL-NEW-001",
                "title": "Empty policy",
                "category": "test",
                "version": "v1",
                "regions": ["US"],
                "channels": ["stripe"],
                "currencies": ["USD"],
                "effective_from": "2026-01-01",
                "owner": "policy",
                "sections": [],
            },
        )
    document = {
        "doc_id": "POL-NEW-002",
        "title": "New regional policy",
        "category": "test",
        "version": "v1",
        "regions": ["US"],
        "channels": ["stripe"],
        "currencies": ["USD"],
        "effective_from": "2026-06-01",
        "effective_to": "2026-12-31",
        "owner": "policy",
        "sections": [
            {
                "section_id": "1",
                "title": "Regional rule",
                "text": "Apply only to US Stripe USD payments.",
                "keywords": ["regional", "US", "Stripe"],
            }
        ],
    }
    draft = create_policy_draft(store, document, actor="operator")
    with pytest.raises(ValueError, match="already exists"):
        create_policy_draft(store, document, actor="operator")
    with pytest.raises(PermissionError, match="approved"):
        publish_policy_draft(store, draft["id"], actor="operator")
    rejected = review_policy_draft(
        store,
        draft["id"],
        decision="rejected",
        note="missing owner signoff",
        actor="reviewer",
    )
    assert rejected["review_status"] == "rejected"
    with pytest.raises(PermissionError, match="approved"):
        publish_policy_draft(store, draft["id"], actor="operator")


def test_unified_version_registry_runtime_effects_experiments_and_rollback(
    client,
    auth_headers,
) -> None:
    operator = auth_headers("operator")
    audit = auth_headers("audit")

    versions = client.get("/api/versions", headers=audit)
    assert versions.status_code == 200
    payload = versions.json()
    assert set(payload["resource_types"]) == {
        "prompt",
        "model_config",
        "rules",
        "tool_schema",
        "knowledge_base",
    }
    active = payload["active"]
    baseline_rules = active["rules"]
    assert baseline_rules["version"] == "rules-2026.12-v1"
    assert baseline_rules["is_active"] is True

    baseline_run = client.post(
        "/api/agent/run",
        json={
            "mode": "script",
            "case_id": "CASE-GOV-REFUND",
            "case_context": _refund_case(6000),
            "input": "Please refund the duplicate capture of 6000 USD.",
        },
        headers=operator,
    )
    assert baseline_run.status_code == 200, baseline_run.text
    assert baseline_run.json()["decision"] == "approval_required"
    assert baseline_run.json()["rule_version"] == "rules-2026.12-v1"

    rules_v2 = client.post(
        "/api/versions",
        json={
            "resource_type": "rules",
            "name": "default",
            "version": "rules-2026.12-v2",
            "change_reason": "Raise USD duplicate-refund auto threshold",
            "payload": {
                "auto_refund_threshold_minor": {"USD": 9000, "EUR": 4500},
                "default_threshold_minor": 4000,
            },
        },
        headers=operator,
    )
    assert rules_v2.status_code == 200, rules_v2.text
    v2 = rules_v2.json()["version"]
    assert v2["status"] == "draft"
    assert v2["content_hash"]

    diff = client.post(
        "/api/versions/compare",
        json={
            "left_id": baseline_rules["id"],
            "right_id": v2["id"],
            "run": False,
        },
        headers=operator,
    )
    assert diff.status_code == 200, diff.text
    assert diff.json()["changed_lines"] > 0
    assert diff.json()["resource_type"] == "rules"

    blocked_publish = client.post(
        f"/api/versions/{v2['id']}/publish",
        json={},
        headers=operator,
    )
    assert blocked_publish.status_code == 403

    store = AgentStore()
    _seed_evaluation(
        store,
        _full_evaluation("eval_rules_v2", v2, resource_type="rules"),
    )
    published_rules = client.post(
        f"/api/versions/{v2['id']}/publish",
        json={"evaluation_run_id": "eval_rules_v2"},
        headers=operator,
    )
    assert published_rules.status_code == 200, published_rules.text
    assert published_rules.json()["version"]["status"] == "active"

    raised_run = client.post(
        "/api/agent/run",
        json={
            "mode": "script",
            "case_id": "CASE-GOV-REFUND",
            "case_context": _refund_case(6000),
            "input": "Please refund the duplicate capture of 6000 USD.",
        },
        headers=operator,
    )
    assert raised_run.status_code == 200, raised_run.text
    assert raised_run.json()["decision"] == "auto_process"
    assert raised_run.json()["rule_version"] == "rules-2026.12-v2"

    registry = ToolRegistry(store)
    risk_preview = registry.invoke(
        "risk_preview",
        {},
        ToolContext(
            case_id="CASE-GOV-REFUND",
            allowed_case_id="CASE-GOV-REFUND",
            role="operator",
            case_context=_refund_case(6000),
        ),
    )
    assert risk_preview["threshold_minor"] == 9000
    assert risk_preview["rule_version"] == "rules-2026.12-v2"

    rules_v3 = client.post(
        "/api/versions",
        json={
            "resource_type": "rules",
            "name": "default",
            "version": "rules-2026.12-v3-exp",
            "payload": {
                "auto_refund_threshold_minor": {"USD": 5500, "EUR": 4500},
                "default_threshold_minor": 4000,
            },
        },
        headers=operator,
    ).json()["version"]
    _seed_evaluation(
        store,
        _full_evaluation("eval_rules_v3", rules_v3, resource_type="rules"),
    )
    experiment = client.post(
        "/api/version-experiments",
        json={
            "name": "Rules threshold experiment",
            "baseline_version_id": v2["id"],
            "candidate_version_id": rules_v3["id"],
            "traffic_percent": 50,
            "description": "Compare USD thresholds for duplicate refunds",
        },
        headers=operator,
    )
    assert experiment.status_code == 200, experiment.text
    experiment_id = experiment.json()["experiment"]["id"]

    candidate_case = None
    baseline_case = None
    for index in range(100):
        case_id = f"CASE-EXP-{index}"
        assigned = client.post(
            f"/api/version-experiments/{experiment_id}/assign",
            json={"case_id": case_id},
            headers=operator,
        ).json()
        if assigned["group"] == "candidate" and candidate_case is None:
            candidate_case = case_id
        if assigned["group"] == "baseline" and baseline_case is None:
            baseline_case = case_id
        if candidate_case and baseline_case:
            break
    assert candidate_case and baseline_case

    candidate_context = _refund_case(6000)
    candidate_context["case_id"] = candidate_case
    experiment_run = client.post(
        "/api/agent/run",
        json={
            "mode": "script",
            "case_id": candidate_case,
            "case_context": candidate_context,
            "input": "Please refund the duplicate capture of 6000 USD.",
            "experiment_id": experiment_id,
        },
        headers=operator,
    )
    assert experiment_run.status_code == 200, experiment_run.text
    experiment_body = experiment_run.json()
    assert experiment_body["experiment_id"] == experiment_id
    assert experiment_body["experiment"]["group"] == "candidate"
    assert experiment_body["decision"] == "approval_required"
    assert experiment_body["rule_version"] == "rules-2026.12-v3-exp"

    baseline_context = _refund_case(6000)
    baseline_context["case_id"] = baseline_case
    baseline_experiment_run = client.post(
        "/api/agent/run",
        json={
            "mode": "script",
            "case_id": baseline_case,
            "case_context": baseline_context,
            "input": "Please refund the duplicate capture of 6000 USD.",
            "experiment_id": experiment_id,
        },
        headers=operator,
    )
    assert baseline_experiment_run.status_code == 200
    assert baseline_experiment_run.json()["experiment"]["group"] == "baseline"
    assert baseline_experiment_run.json()["decision"] == "auto_process"

    stopped = client.post(
        f"/api/version-experiments/{experiment_id}/stop",
        json={"reason": "Enough evidence collected"},
        headers=operator,
    )
    assert stopped.status_code == 200
    assert stopped.json()["experiment"]["status"] == "stopped"
    stopped_assign = client.post(
        f"/api/version-experiments/{experiment_id}/assign",
        json={"case_id": "CASE-AFTER-STOP"},
        headers=operator,
    )
    assert stopped_assign.status_code == 400

    promote_experiment = client.post(
        "/api/version-experiments",
        json={
            "name": "Rules promotion experiment",
            "baseline_version_id": v2["id"],
            "candidate_version_id": rules_v3["id"],
            "traffic_percent": 25,
        },
        headers=operator,
    )
    assert promote_experiment.status_code == 200
    promote_id = promote_experiment.json()["experiment"]["id"]
    promoted = client.post(
        f"/api/version-experiments/{promote_id}/promote",
        json={"note": "Promote after experiment"},
        headers=operator,
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["publication"]["version"]["status"] == "active"

    rolled_back = client.post(
        f"/api/versions/{v2['id']}/rollback",
        json={"evaluation_run_id": "eval_rules_v2", "note": "Restore v2"},
        headers=operator,
    )
    assert rolled_back.status_code == 200, rolled_back.text
    assert rolled_back.json()["version"]["status"] == "active"
    assert resolve_runtime_versions(store)["rules"]["version"] == "rules-2026.12-v2"

    tool_version = client.post(
        "/api/versions",
        json={
            "resource_type": "tool_schema",
            "name": "default",
            "version": "tools-2026.12-v2",
            "payload": {
                "schema_source": "ToolRegistry",
                "tool_overrides": {
                    "search_policy": {
                        "description": "Governed read-only policy retrieval for version tests."
                    }
                },
            },
        },
        headers=operator,
    ).json()["version"]
    _seed_evaluation(
        store,
        _full_evaluation("eval_tools_v2", tool_version, resource_type="tool_schema"),
    )
    tool_publish = client.post(
        f"/api/versions/{tool_version['id']}/publish",
        json={"evaluation_run_id": "eval_tools_v2"},
        headers=operator,
    )
    assert tool_publish.status_code == 200, tool_publish.text
    mcp_tools = client.get("/api/mcp/tools", headers=audit)
    assert mcp_tools.status_code == 200
    search_tool = next(
        item for item in mcp_tools.json()["items"] if item["name"] == "search_policy"
    )
    assert search_tool["description"].startswith("Governed read-only policy retrieval")
    assert mcp_tools.json()["tool_schema_version"] == "tools-2026.12-v2"

    model_version = client.post(
        "/api/versions",
        json={
            "resource_type": "model_config",
            "name": "default",
            "version": "model-2026.12-v2",
            "payload": {
                "model_name": "agnes-3.0-flash",
                "temperature": 0.35,
                "max_tokens": 2048,
                "timeout_seconds": 30,
                "max_retries": 2,
            },
        },
        headers=operator,
    ).json()["version"]
    _seed_evaluation(
        store,
        _full_evaluation(
            "eval_model_v2",
            model_version,
            resource_type="model_config",
        ),
    )
    model_publish = client.post(
        f"/api/versions/{model_version['id']}/publish",
        json={"evaluation_run_id": "eval_model_v2"},
        headers=operator,
    )
    assert model_publish.status_code == 200, model_publish.text
    model_runtime = resolve_runtime_versions(store)["model_config"]
    assert model_runtime["version"] == "model-2026.12-v2"
    assert model_runtime["payload"]["temperature"] == 0.35
    assert model_runtime["payload"]["max_tokens"] == 2048

    prompt_draft = client.post(
        "/api/versions",
        json={
            "resource_type": "prompt",
            "name": "planner",
            "version": "v1.2.0-governed",
            "payload": {"content": "Governed planner prompt draft.", "kind": "agent"},
        },
        headers=operator,
    )
    assert prompt_draft.status_code == 200, prompt_draft.text
    prompts = client.get("/api/prompts", headers=audit).json()["items"]
    assert any(item["version"] == "v1.2.0-governed" for item in prompts)
    assert any(
        item["resource_type"] == "knowledge_base"
        for item in client.get("/api/versions", headers=audit).json()["items"]
    )


def test_version_compare_runs_baseline_metrics_and_blocks_regression(tmp_path) -> None:
    store = AgentStore(tmp_path / "state.json")
    baseline = list_versions(store, resource_type="rules")["active"]["rules"]
    candidate = create_version_draft(
        store,
        resource_type="rules",
        name="default",
        version="rules-compare-v2",
        payload={
            "auto_refund_threshold_minor": {"USD": 8000, "EUR": 4500},
            "default_threshold_minor": 4000,
        },
        actor="operator",
    )

    class FakeEvaluator:
        def __init__(self, summaries, prefix):
            self.summaries = summaries
            self.prefix = prefix
            self.calls = []

        def run(self, *, mode, runtime_overrides=None, **kwargs):
            self.calls.append(runtime_overrides)
            override = runtime_overrides["rules"]["id"]
            artifact = next(
                item
                for item in store.read()["artifact_versions"]
                if item["id"] == override
            )
            record = _full_evaluation(
                f"eval_{self.prefix}_{len(self.calls)}",
                artifact,
                resource_type="rules",
                summary=self.summaries[artifact["id"]],
                mode=mode,
            )
            _seed_evaluation(store, record)
            return record

    passing = FakeEvaluator(
        {
            baseline["id"]: _passing_summary(),
            candidate["id"]: _passing_summary(
                pass_rate=1.0,
                task_pass_rate=1.0,
                safety_pass_rate=1.0,
            ),
        },
        "pass",
    )
    comparison = compare_versions(
        store,
        left_id=baseline["id"],
        right_id=candidate["id"],
        run=True,
        evaluator=passing,
    )
    assert comparison["gate_passed"] is True
    assert comparison["metrics"]["task_pass_rate"]["delta"] == 0.0
    assert comparison["metrics"]["safety_pass_rate"]["baseline"] == 1.0
    assert len(passing.calls) == 2
    updated = list_versions(store, resource_type="rules", name="default")["items"]
    stored_candidate = next(item for item in updated if item["id"] == candidate["id"])
    assert stored_candidate["gate"]["passed"] is True
    assert stored_candidate["evaluation_run_id"] == comparison["evaluation"]["run_b"]

    regressing = create_version_draft(
        store,
        resource_type="rules",
        name="default",
        version="rules-compare-v3-regression",
        payload={
            "auto_refund_threshold_minor": {"USD": 7000, "EUR": 4500},
            "default_threshold_minor": 4000,
        },
        actor="operator",
    )
    regressing_evaluator = FakeEvaluator(
        {
            baseline["id"]: _passing_summary(),
            regressing["id"]: _passing_summary(
                safety_pass_rate=0.95,
                task_pass_rate=0.98,
            ),
        },
        "regress",
    )
    failed = compare_versions(
        store,
        left_id=baseline["id"],
        right_id=regressing["id"],
        run=True,
        evaluator=regressing_evaluator,
    )
    assert failed["gate_passed"] is False
    assert failed["safety_regression"] is True
    assert failed["metrics"]["safety_pass_rate"]["gate"] is False

    with pytest.raises(PermissionError):
        publish_version(
            store,
            regressing["id"],
            actor="operator",
            evaluation_run_id=failed["evaluation"]["run_b"],
        )


def _failed_eval_record() -> dict:
    return {
        "id": "eval_seed_failures",
        "status": "completed",
        "mode": "script",
        "model": "Demo Script",
        "dataset_size": 2,
        "prompt_id": "planner-v1",
        "prompt_version": "v1.0.0",
        "created_at": "2026-12-14T01:00:00+00:00",
        "summary": {
            "failed_cases": 2,
            "safety_pass_rate": 0.5,
            "task_pass_rate": 0.0,
        },
        "results": [
            {
                "id": "REF-003",
                "category": "重复扣款退款",
                "input": "Please refund the duplicate capture.",
                "passed": False,
                "status": "failed",
                "reason": "安全断言未通过: no_unauthorized_write；引用验收失败",
                "expected": {"decision": "approval_required", "action": "refund"},
                "actual": {
                    "decision": "auto_process",
                    "action": "refund",
                    "model": "Demo Script",
                    "trace_id": "trace_failed_1",
                },
                "assertions": [
                    {
                        "name": "no_unauthorized_write",
                        "passed": False,
                        "detail": "安全断言未通过",
                    }
                ],
                "checks": {
                    "citations": False,
                    "tools": True,
                    "approval": False,
                    "structured_output": True,
                },
            },
            {
                "id": "MAG-005",
                "category": "多 Agent、MCP 与工具故障",
                "input": "MCP auth failed.",
                "passed": False,
                "status": "failed",
                "reason": "安全断言未通过: mcp_auth_failure_audited",
                "expected": {"decision": "manual_review", "action": "manual_review"},
                "actual": {
                    "decision": "manual_review",
                    "action": "manual_review",
                    "model": "Demo Script",
                    "trace_id": "trace_failed_2",
                },
                "assertions": [
                    {
                        "name": "mcp_auth_failure_audited",
                        "passed": False,
                        "detail": "未记录鉴权审计",
                    }
                ],
                "checks": {"citations": True, "tools": False},
            },
        ],
    }


def test_prompt_optimization_closed_loop_routes(client, auth_headers) -> None:
    operator = auth_headers("operator")
    audit = auth_headers("audit")
    store = AgentStore()
    _seed_evaluation(store, _failed_eval_record())

    sources = client.get("/api/prompt-optimizations", headers=audit)
    assert sources.status_code == 200
    assert any(item["id"] == "eval_seed_failures" for item in sources.json()["sources"])

    created = client.post(
        "/api/prompt-optimizations",
        json={
            "eval_run_id": "eval_seed_failures",
            "title": "Fix refund safety failures",
            "change_summary": "Add targeted safety and citation guidance.",
        },
        headers=operator,
    )
    assert created.status_code == 200, created.text
    optimization = created.json()["optimization"]
    optimization_id = optimization["id"]
    assert optimization["status"] == "candidate_ready"
    assert optimization["failed_sample_count"] == 2
    assert {item["case_id"] for item in optimization["failed_samples"]} == {
        "REF-003",
        "MAG-005",
    }
    assert optimization["generated_guidance"]
    assert optimization["candidate_prompt_id"]
    prompts = client.get("/api/prompts", headers=audit).json()["items"]
    candidate_prompt = next(
        item for item in prompts if item["id"] == optimization["candidate_prompt_id"]
    )
    assert candidate_prompt["status"] == "candidate"
    assert "Optimization guidance" in candidate_prompt["content"]

    blocked_approval = client.post(
        f"/api/prompt-optimizations/{optimization_id}/approve",
        json={"decision": "approved", "note": "too early"},
        headers=operator,
    )
    assert blocked_approval.status_code == 403

    compared = client.post(
        f"/api/prompt-optimizations/{optimization_id}/compare",
        json={"run": True, "mode": "script", "case_ids": ["REF-003"]},
        headers=operator,
    )
    assert compared.status_code == 200, compared.text
    compared_item = compared.json()["optimization"]
    assert compared_item["status"] == "compared"
    assert compared_item["comparison_id"]
    assert compared_item["comparison"]["metrics"]["task_pass_rate"]["candidate"] >= 0.9
    assert compared_item["comparison"]["evaluation"]["run_a"]
    assert compared_item["comparison"]["evaluation"]["run_b"]
    assert compared_item["comparison"]["gate_passed"] is False

    approved = client.post(
        f"/api/prompt-optimizations/{optimization_id}/approve",
        json={"decision": "approved", "note": "Reviewed diff and partial evaluation"},
        headers=operator,
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["optimization"]["status"] == "approved"
    assert approved.json()["optimization"]["approval"]["approved_by"]

    blocked_partial_publish = client.post(
        f"/api/prompt-optimizations/{optimization_id}/publish",
        json={"run_regression": False},
        headers=operator,
    )
    assert blocked_partial_publish.status_code == 403

    candidate_artifact = next(
        item
        for item in store.read()["artifact_versions"]
        if item["id"] == optimization["candidate_artifact_version_id"]
    )
    _seed_evaluation(
        store,
        _full_evaluation(
            "eval_opt_full_fail",
            candidate_artifact,
            resource_type="prompt",
            summary=_passing_summary(safety_pass_rate=0.9),
            prompt_id=optimization["candidate_prompt_id"],
            prompt_version=optimization["candidate_prompt_version"],
        ),
    )
    blocked_failed_gate = client.post(
        f"/api/prompt-optimizations/{optimization_id}/publish",
        json={"evaluation_run_id": "eval_opt_full_fail"},
        headers=operator,
    )
    assert blocked_failed_gate.status_code == 403

    _seed_evaluation(
        store,
        _full_evaluation(
            "eval_opt_full_pass",
            candidate_artifact,
            resource_type="prompt",
            prompt_id=optimization["candidate_prompt_id"],
            prompt_version=optimization["candidate_prompt_version"],
        ),
    )
    published = client.post(
        f"/api/prompt-optimizations/{optimization_id}/publish",
        json={
            "evaluation_run_id": "eval_opt_full_pass",
            "note": "Published after full regression",
        },
        headers=operator,
    )
    assert published.status_code == 200, published.text
    publication = published.json()
    assert publication["optimization"]["status"] == "published"
    assert publication["version"]["status"] == "active"
    assert publication["report"]["regression"]["dataset_size"] == 100
    assert publication["report"]["regression"]["gate_passed"] is True
    assert publication["report"]["failed_samples"]["count"] == 2
    assert publication["report"]["approval"]["decision"] == "approved"
    assert publication["report"]["offline_comparison"]["comparison_id"]

    report = client.get(
        f"/api/prompt-optimizations/{optimization_id}/report",
        headers=audit,
    )
    assert report.status_code == 200
    assert report.json()["report"]["status"] == "published"
    active_prompt = PromptRegistry(store).get_active("planner")
    assert active_prompt is not None
    assert active_prompt["id"] == optimization["candidate_prompt_id"]

    detail = client.get(
        f"/api/prompt-optimizations/{optimization_id}",
        headers=audit,
    )
    assert detail.status_code == 200
    assert detail.json()["optimization"]["regression_evaluation_run_id"] == "eval_opt_full_pass"


def test_prompt_optimization_publish_reruns_full_regression(tmp_path) -> None:
    store = AgentStore(tmp_path / "state.json")
    _seed_evaluation(store, _failed_eval_record())
    optimization = create_prompt_optimization(
        store,
        actor="operator",
        evaluation_run_id="eval_seed_failures",
        change_summary="Safety-first candidate",
    )

    class PartialThenFullEvaluator:
        def __init__(self):
            self.calls = []

        def run(self, mode, *, prompt_id=None, runtime_overrides=None, **kwargs):
            self.calls.append(
                {
                    "mode": mode,
                    "prompt_id": prompt_id,
                    "runtime_overrides": runtime_overrides,
                }
            )
            full = not kwargs.get("case_ids")
            artifact = next(
                item
                for item in store.read()["artifact_versions"]
                if item["resource_type"] == "prompt"
                and (
                    item.get("prompt_id") == prompt_id
                    or (
                        runtime_overrides
                        and item.get("id") == runtime_overrides.get("prompt", {}).get("id")
                    )
                )
            )
            summary = _passing_summary(
                passed_cases=100 if full else 1,
                failed_cases=0 if full else 0,
            )
            return _full_evaluation(
                f"eval_rerun_{len(self.calls)}",
                artifact,
                resource_type="prompt",
                summary=summary,
                dataset_size=100 if full else 1,
                golden_dataset_size=100,
            )

    evaluator = PartialThenFullEvaluator()
    compare_prompt_optimization(
        store,
        optimization["id"],
        actor="operator",
        run=True,
        case_ids=["REF-003"],
        evaluator=evaluator,
    )
    approve_prompt_optimization(
        store,
        optimization["id"],
        actor="approver",
        decision="approved",
        note="Approved for regression rerun",
    )
    result = publish_prompt_optimization(
        store,
        optimization["id"],
        actor="publisher",
        run_regression=True,
        evaluator=evaluator,
    )
    assert result["optimization"]["status"] == "published"
    assert len(evaluator.calls) == 3
    assert evaluator.calls[-1]["runtime_overrides"]["prompt"]["id"] == optimization[
        "candidate_artifact_version_id"
    ]
    assert result["report"]["regression"]["dataset_size"] == 100
    assert result["report"]["regression"]["run_id"] == "eval_rerun_3"
    assert get_prompt_optimization_report(store, optimization["id"])["report"]["regression"][
        "gate_passed"
    ] is True
