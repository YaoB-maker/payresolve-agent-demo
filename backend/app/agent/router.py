from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Body, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ..config import get_settings
from ..models import User
from ..routes.deps import AuthUser, OperationsActor
from ..schemas import EmptyRequest, MemoryRequest
from .evaluator import EvaluatorService
from .governance import (
    approve_prompt_optimization,
    assign_experiment,
    compare_prompt_optimization,
    compare_versions,
    create_experiment,
    create_policy_draft,
    create_prompt_optimization,
    create_version_draft,
    get_prompt_optimization,
    get_prompt_optimization_report,
    get_version,
    list_experiments,
    list_policy_governance,
    list_prompt_optimizations,
    list_versions,
    promote_experiment,
    publish_policy_draft,
    publish_prompt_optimization,
    publish_version,
    reindex_policies,
    resolve_runtime_versions,
    review_policy_draft,
    rollback_policy,
    rollback_version,
    stop_experiment,
)
from .mcp_protocol import McpServer
from .memory import MemoryService
from .model_gateway import (
    ModelConfigurationError,
    ModelGateway,
    ModelGatewayError,
    SecretValue,
)
from .multi_agent import MultiAgentOrchestrator
from .observability import AlertService, TraceRepository
from .policies import PolicyDocument, PolicyRepository
from .prompts import PromptRegistry
from .store import AgentStore
from .tools import ToolRegistry, TOOL_SCHEMA_VERSION


router = APIRouter(tags=["agent"])


class EvaluationRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["script", "agnes"] = "script"
    prompt_id: str | None = Field(default=None, min_length=1, max_length=128)
    case_ids: list[str] | None = Field(default=None, min_length=1, max_length=100)
    runtime_overrides: dict[str, Any] | None = None


class PromptCompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt_a: str = Field(min_length=1, max_length=128)
    prompt_b: str = Field(min_length=1, max_length=128)
    run: bool = True
    mode: Literal["script", "agnes"] = "script"
    case_ids: list[str] | None = Field(default=None, min_length=1, max_length=100)


class PromptCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=128)
    name: str = Field(min_length=1, max_length=80)
    kind: str = Field(default="agent", min_length=1, max_length=40)
    version: str = Field(min_length=1, max_length=40)
    content: str = Field(min_length=1, max_length=20_000)


class AgentRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_context: dict[str, Any] = Field(default_factory=dict)
    input: str = Field(default="", max_length=4000)
    messages: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    mode: Literal["script", "agnes"] = "script"
    prompt_id: str | None = Field(default=None, max_length=128)
    case_id: str | None = Field(default=None, max_length=128)
    customer_id: str | None = Field(default=None, max_length=128)
    experiment_id: str | None = Field(default=None, max_length=128)
    runtime_overrides: dict[str, Any] | None = None
    dry_run: bool = True


class AlertAckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(default="", max_length=300)


class PolicySectionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    section_id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=20_000)
    keywords: list[str] = Field(default_factory=list, max_length=40)


class PolicyDraftCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document: dict[str, Any] | None = None
    copy_from: str | None = Field(default=None, max_length=160)
    change_reason: str = Field(default="", max_length=1000)
    doc_id: str | None = Field(default=None, max_length=80)
    title: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=80)
    version: str | None = Field(default=None, max_length=40)
    regions: list[str] | None = None
    channels: list[str] | None = None
    currencies: list[str] | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    owner: str | None = Field(default=None, max_length=120)
    sections: list[PolicySectionCreateRequest] | None = None


class PolicyReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=1000)


class PolicyPublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evaluation_run_id: str | None = Field(default=None, max_length=128)
    note: str = Field(default="", max_length=1000)
    backend: Literal["auto", "memory", "pgvector", "postgresql", "postgres", "pg"] | None = None


class PolicyRollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_version: str = Field(min_length=1, max_length=40)
    evaluation_run_id: str | None = Field(default=None, max_length=128)
    note: str = Field(default="", max_length=1000)
    backend: Literal["auto", "memory", "pgvector", "postgresql", "postgres", "pg"] | None = None


class PolicyReindexRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=1000)
    backend: Literal["auto", "memory", "pgvector", "postgresql", "postgres", "pg"] | None = None


class VersionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resource_type: Literal[
        "prompt",
        "model_config",
        "rules",
        "tool_schema",
        "knowledge_base",
    ]
    name: str = Field(min_length=1, max_length=80)
    version: str = Field(min_length=1, max_length=80)
    payload: dict[str, Any]
    change_reason: str = Field(default="", max_length=1000)
    based_on_version_id: str | None = Field(default=None, max_length=128)


class VersionCompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    left_id: str = Field(min_length=1, max_length=160)
    right_id: str = Field(min_length=1, max_length=160)
    run: bool = False
    mode: Literal["script", "agnes"] = "script"
    case_ids: list[str] | None = Field(default=None, min_length=1, max_length=100)


class VersionPublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evaluation_run_id: str | None = Field(default=None, max_length=128)
    note: str = Field(default="", max_length=1000)
    backend: Literal["auto", "memory", "pgvector", "postgresql", "postgres", "pg"] | None = None


class VersionRollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evaluation_run_id: str | None = Field(default=None, max_length=128)
    note: str = Field(default="", max_length=1000)
    backend: Literal["auto", "memory", "pgvector", "postgresql", "postgres", "pg"] | None = None


class ExperimentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    baseline_version_id: str = Field(min_length=1, max_length=160)
    candidate_version_id: str = Field(min_length=1, max_length=160)
    traffic_percent: int = Field(default=10, ge=1, le=50)
    description: str = Field(default="", max_length=1000)


class ExperimentAssignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(min_length=1, max_length=128)


class ExperimentDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=1000)
    note: str = Field(default="", max_length=1000)


class PromptOptimizationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    eval_run_id: str | None = Field(default=None, max_length=128)
    title: str = Field(default="", max_length=200)
    change_summary: str = Field(default="", max_length=2000)
    failure_samples: list[dict[str, Any]] | None = Field(default=None, max_length=100)


class PromptOptimizationCompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run: bool = True
    mode: Literal["script", "agnes"] = "script"
    case_ids: list[str] | None = Field(default=None, min_length=1, max_length=100)


class PromptOptimizationApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=1000)


class PromptOptimizationPublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evaluation_run_id: str | None = Field(default=None, max_length=128)
    run_regression: bool = True
    mode: Literal["script", "agnes"] = "script"
    note: str = Field(default="", max_length=1000)


def _store() -> AgentStore:
    return AgentStore()


def _gateway_config(
    store: AgentStore | None = None,
    runtime_versions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    config: dict[str, Any] = {
        "base_url": settings.agnes_base_url,
        "model_name": settings.agnes_model,
        "timeout": settings.agnes_timeout_seconds,
    }
    runtime = runtime_versions
    if runtime is None and store is not None:
        runtime = resolve_runtime_versions(store)
    if runtime:
        payload = (runtime.get("model_config") or {}).get("payload") or {}
        if payload.get("model_name"):
            config["model_name"] = payload["model_name"]
        if payload.get("temperature") is not None:
            config["temperature"] = payload["temperature"]
        if payload.get("max_tokens") is not None:
            config["max_tokens"] = payload["max_tokens"]
        if payload.get("timeout_seconds") is not None:
            config["timeout"] = payload["timeout_seconds"]
        if payload.get("max_retries") is not None:
            config["max_retries"] = payload["max_retries"]
    if settings.agnes_api_key:
        config["api_key"] = SecretValue(settings.agnes_api_key)
    if settings.agnes_key_file:
        config["key_file"] = settings.agnes_key_file
    return config


def _evaluator(store: AgentStore) -> EvaluatorService:
    return EvaluatorService(store, gateway_config=_gateway_config(store))


def _actor(user: User) -> str:
    return user.email or user.id


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, KeyError):
        message = str(exc).strip("'\"")
        return HTTPException(status_code=404, detail=message)
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, (ModelConfigurationError, ModelGatewayError)):
        return HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}")


def _policy_dict(document: PolicyDocument) -> dict[str, Any]:
    payload = document.model_dump(mode="json")
    payload.update(
        {
            "id": document.doc_id,
            "section_count": len(document.sections),
            "content": "\n\n".join(
                f"[{section.section_id}] {section.title}\n{section.text}"
                for section in document.sections
            ),
        }
    )
    return payload


def _prompt_dict(
    prompt: dict[str, Any],
    store: AgentStore,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    runs = (state or store.read()).get("eval_runs", [])
    latest_run = next(
        (
            run
            for run in reversed(runs)
            if run.get("prompt_id") == prompt.get("id")
            and run.get("prompt_version") == prompt.get("version")
        ),
        None,
    )
    active = prompt.get("status") == "active"
    if latest_run is None:
        gate_status = "NOT_RUN"
    elif latest_run.get("status") != "completed":
        gate_status = "FAILED"
    elif (latest_run.get("summary") or {}).get("gate_passed"):
        gate_status = "PASSED"
    else:
        gate_status = "FAILED"
    return {
        **prompt,
        "is_active": active,
        "active": active,
        "owner": prompt.get("owner") or "platform",
        "gate_status": gate_status,
        "latest_eval_id": latest_run.get("id") if latest_run else None,
        "latest_eval_at": latest_run.get("created_at") if latest_run else None,
    }


@router.get("/api/policies")
def get_policies(_user: AuthUser) -> dict[str, Any]:
    store = _store()
    repository = PolicyRepository(store=store)
    documents = repository.documents(include_archived=True)
    governance = list_policy_governance(store)
    draft_by_key = {
        (
            (entry.get("document") or {}).get("doc_id"),
            (entry.get("document") or {}).get("version"),
        ): entry
        for entry in governance.get("drafts") or []
    }
    items = []
    for document in documents:
        item = _policy_dict(document)
        draft = draft_by_key.get((document.doc_id, document.version))
        if draft is not None:
            item.update(
                {
                    "draft_id": draft.get("id"),
                    "review_status": draft.get("review_status"),
                    "content_hash": draft.get("content_hash"),
                    "artifact_version_id": draft.get("artifact_version_id"),
                }
            )
        items.append(item)
    return {
        "items": items,
        "policies": items,
        "documents": items,
        "total": len(items),
        "published_count": sum(1 for item in documents if item.status == "published"),
        "archived_count": sum(1 for item in documents if item.status == "archived"),
        "draft_count": sum(1 for item in documents if item.status == "draft"),
        "category_count": len({item.category for item in documents}),
        "kb_version": repository.version,
        "retrieval_backend": repository.backend,
        "backend_info": repository.backend_info(),
        "drafts": governance.get("drafts") or [],
        "releases": governance.get("releases") or [],
        "active_kb": governance.get("active_kb"),
        "index_version": governance.get("index_version"),
    }


@router.get("/api/policies/search")
def search_policies(
    _user: AuthUser,
    q: str | None = Query(default=None, min_length=2, max_length=500),
    query: str | None = Query(default=None, min_length=2, max_length=500),
    as_of: date | None = Query(default=None),
    region: str | None = Query(default=None, max_length=16),
    channel: str | None = Query(default=None, max_length=40),
    currency: str | None = Query(default=None, max_length=8),
    category: str | None = Query(default=None, max_length=60),
    top_k: int = Query(default=5, ge=1, le=5),
) -> dict[str, Any]:
    text = (query or q or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="q or query is required")
    repository = PolicyRepository(store=_store())
    return repository.retrieve(
        text,
        as_of=as_of,
        region=region.upper() if region else None,
        channel=channel.lower() if channel else None,
        currency=currency.upper() if currency else None,
        category=category,
        top_k=top_k,
    )


@router.get("/api/policies/{doc_id}/versions")
def get_policy_versions(doc_id: str, _user: AuthUser) -> dict[str, Any]:
    repository = PolicyRepository(store=_store())
    documents = repository.versions(doc_id)
    if not documents:
        raise HTTPException(status_code=404, detail=f"Policy not found: {doc_id}")
    items = [_policy_dict(document) for document in documents]
    return {
        "doc_id": doc_id,
        "items": items,
        "documents": items,
        "versions": [document.version for document in documents],
        "kb_version": repository.version,
    }


@router.get("/api/policies/{doc_id}/versions/compare")
def compare_policy_versions(
    doc_id: str,
    left: str,
    right: str,
    _user: AuthUser,
) -> dict[str, Any]:
    repository = PolicyRepository(store=_store())
    try:
        return repository.compare_versions(doc_id, left, right)
    except KeyError as exc:
        raise _http_error(exc) from exc


@router.post("/api/policies/drafts")
def create_policy_draft_route(
    payload: PolicyDraftCreateRequest,
    user: OperationsActor,
) -> dict[str, Any]:
    direct = payload.model_dump(
        exclude_none=True,
        exclude={"document", "copy_from", "change_reason"},
    )
    raw = dict(payload.document or {})
    raw.update(direct)
    if payload.copy_from:
        raw["copy_from"] = payload.copy_from
    raw["change_reason"] = payload.change_reason
    try:
        draft = create_policy_draft(_store(), raw, actor=_actor(user))
    except Exception as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "item": draft.get("item"), "draft": draft}


@router.post("/api/policies/drafts/{draft_id}/review")
def review_policy_draft_route(
    draft_id: str,
    payload: PolicyReviewRequest,
    user: OperationsActor,
) -> dict[str, Any]:
    try:
        draft = review_policy_draft(
            _store(),
            draft_id,
            decision=payload.decision,
            note=payload.note,
            actor=_actor(user),
        )
    except Exception as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "item": draft.get("item"), "draft": draft}


@router.post("/api/policies/drafts/{draft_id}/publish")
def publish_policy_draft_route(
    draft_id: str,
    user: OperationsActor,
    payload: PolicyPublishRequest | None = Body(default=None),
) -> dict[str, Any]:
    payload = payload or PolicyPublishRequest()
    try:
        result = publish_policy_draft(
            _store(),
            draft_id,
            actor=_actor(user),
            evaluation_run_id=payload.evaluation_run_id,
            note=payload.note,
            backend=payload.backend,
        )
    except Exception as exc:
        raise _http_error(exc) from exc
    return result


@router.post("/api/policies/reindex")
def reindex_policies_route(
    user: OperationsActor,
    payload: PolicyReindexRequest | None = Body(default=None),
) -> dict[str, Any]:
    payload = payload or PolicyReindexRequest()
    try:
        return reindex_policies(
            _store(),
            actor=_actor(user),
            reason=payload.reason,
            backend=payload.backend,
        )
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/api/policies/{doc_id}/rollback")
def rollback_policy_route(
    doc_id: str,
    payload: PolicyRollbackRequest,
    user: OperationsActor,
) -> dict[str, Any]:
    try:
        return rollback_policy(
            _store(),
            doc_id,
            target_version=payload.target_version,
            actor=_actor(user),
            evaluation_run_id=payload.evaluation_run_id,
            note=payload.note,
            backend=payload.backend,
        )
    except Exception as exc:
        raise _http_error(exc) from exc


@router.get("/api/memories/{customer_id}")
def get_agent_memories(customer_id: str, _user: AuthUser) -> dict[str, Any]:
    items = MemoryService(_store()).list(customer_id)
    return {"customer_id": customer_id, "items": items, "memories": items, "total": len(items)}


@router.post("/api/memories/{customer_id}")
def upsert_agent_memory(
    customer_id: str,
    payload: MemoryRequest,
    user: OperationsActor,
) -> dict[str, Any]:
    try:
        item = MemoryService(_store()).upsert(
            customer_id,
            key=payload.key,
            value=payload.value,
            confirmed=payload.confirmed,
            actor=_actor(user),
        )
    except ValueError as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "item": item, "memory": item}


@router.delete("/api/memories/{customer_id}/{key}")
def delete_agent_memory(
    customer_id: str,
    key: str,
    user: OperationsActor,
) -> dict[str, Any]:
    deleted = MemoryService(_store()).delete(customer_id, key, actor=_actor(user))
    return {"ok": True, "deleted": deleted, "customer_id": customer_id, "key": key}


@router.post("/api/memories/{customer_id}/reset")
def reset_agent_memories(customer_id: str, user: OperationsActor) -> dict[str, Any]:
    count = MemoryService(_store()).reset(customer_id, actor=_actor(user))
    return {"ok": True, "deleted": count, "customer_id": customer_id}


@router.get("/api/evaluations/latest")
def get_latest_evaluation(
    response: Response,
    _user: AuthUser,
    dataset_size: int | None = Query(default=None, ge=1, le=100),
) -> dict[str, Any] | None:
    run = EvaluatorService(_store()).latest(dataset_size=dataset_size)
    if run is None:
        response.headers["X-Evaluation-Status"] = "not_run"
        return None
    response.headers["X-Evaluation-Status"] = str(run.get("status") or "unknown")
    return run


@router.get("/api/evaluations")
def list_evaluations(
    _user: AuthUser,
    limit: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    runs = list(_store().read().get("eval_runs") or [])
    runs.reverse()
    items = []
    for run in runs[:limit]:
        summary = run.get("summary") or {}
        failed_cases = [
            {
                "case_id": item.get("id"),
                "reason": item.get("reason"),
            }
            for item in run.get("results") or []
            if item.get("passed") is False
        ]
        items.append(
            {
                "id": run.get("id"),
                "status": run.get("status"),
                "mode": run.get("mode"),
                "model": run.get("model"),
                "created_at": run.get("created_at"),
                "prompt_id": run.get("prompt_id"),
                "prompt_version": run.get("prompt_version"),
                "kb_version": run.get("kb_version"),
                "rule_version": run.get("rule_version"),
                "tool_schema_version": run.get("tool_schema_version"),
                "model_config_version": run.get("model_config_version"),
                "dataset_size": run.get("dataset_size"),
                "summary": summary,
                "failed_cases": failed_cases,
            }
        )
    return {"items": items, "runs": items, "total": len(runs)}


@router.post("/api/evaluations/run")
def run_evaluation(
    payload: EvaluationRunRequest,
    user: OperationsActor,
) -> dict[str, Any]:
    store = _store()
    try:
        return _evaluator(store).run(
            payload.mode,
            prompt_id=payload.prompt_id,
            case_ids=payload.case_ids,
            persist=True,
            actor=_actor(user),
            runtime_overrides=payload.runtime_overrides,
        )
    except Exception as exc:
        raise _http_error(exc) from exc


@router.get("/api/prompts")
def get_prompts(_user: AuthUser) -> dict[str, Any]:
    store = _store()
    registry = PromptRegistry(store)
    snapshot = store.read()
    items = [_prompt_dict(prompt, store, snapshot) for prompt in registry.list()]
    return {"items": items, "prompts": items, "total": len(items)}


@router.post("/api/prompts")
def create_prompt(
    payload: PromptCreateRequest,
    user: OperationsActor,
) -> dict[str, Any]:
    store = _store()
    registry = PromptRegistry(store)
    try:
        prompt = registry.create_version(
            {
                **payload.model_dump(exclude={"id"}),
                "id": payload.id,
                "actor": _actor(user),
            }
        )
    except ValueError as exc:
        raise _http_error(exc) from exc
    item = _prompt_dict(prompt, store)
    return {"ok": True, "item": item, "prompt": item}


@router.post("/api/prompts/compare")
def compare_prompts(
    payload: PromptCompareRequest,
    user: OperationsActor,
) -> dict[str, Any]:
    if payload.prompt_a == payload.prompt_b:
        raise HTTPException(status_code=400, detail="prompt_a and prompt_b must differ")
    store = _store()
    registry = PromptRegistry(store)
    try:
        return registry.compare(
            prompt_a=payload.prompt_a,
            prompt_b=payload.prompt_b,
            run=payload.run,
            mode=payload.mode,
            evaluator=_evaluator(store),
            case_ids=payload.case_ids,
        )
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/api/prompts/{prompt_id}/activate")
def activate_prompt(
    prompt_id: str,
    user: OperationsActor,
    _payload: EmptyRequest | None = Body(default=None),
) -> dict[str, Any]:
    store = _store()
    try:
        prompt = PromptRegistry(store).activate(prompt_id, actor=_actor(user))
    except Exception as exc:
        raise _http_error(exc) from exc
    item = _prompt_dict(prompt, store)
    return {"ok": True, "item": item, "prompt": item}


@router.get("/api/versions")
def get_versions(
    _user: AuthUser,
    resource_type: str | None = Query(default=None, max_length=40),
    status: str | None = Query(default=None, max_length=40),
    name: str | None = Query(default=None, max_length=80),
) -> dict[str, Any]:
    return list_versions(
        _store(),
        resource_type=resource_type,
        status=status,
        name=name,
    )


@router.post("/api/versions")
def create_version_route(
    payload: VersionCreateRequest,
    user: OperationsActor,
) -> dict[str, Any]:
    try:
        version = create_version_draft(
            _store(),
            resource_type=payload.resource_type,
            name=payload.name,
            version=payload.version,
            payload=payload.payload,
            actor=_actor(user),
            change_reason=payload.change_reason,
            based_on_version_id=payload.based_on_version_id,
        )
    except Exception as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "item": version, "version": version}


@router.post("/api/versions/compare")
def compare_versions_route(
    payload: VersionCompareRequest,
    user: OperationsActor,
) -> dict[str, Any]:
    try:
        return compare_versions(
            _store(),
            left_id=payload.left_id,
            right_id=payload.right_id,
            run=payload.run,
            mode=payload.mode,
            case_ids=payload.case_ids,
            actor=_actor(user),
            evaluator=_evaluator(_store()),
        )
    except Exception as exc:
        raise _http_error(exc) from exc


@router.get("/api/versions/{version_id}")
def get_version_route(version_id: str, _user: AuthUser) -> dict[str, Any]:
    try:
        version = get_version(_store(), version_id)
    except Exception as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "item": version, "version": version}


@router.post("/api/versions/{version_id}/publish")
def publish_version_route(
    version_id: str,
    user: OperationsActor,
    payload: VersionPublishRequest | None = Body(default=None),
) -> dict[str, Any]:
    payload = payload or VersionPublishRequest()
    try:
        return publish_version(
            _store(),
            version_id,
            actor=_actor(user),
            evaluation_run_id=payload.evaluation_run_id,
            note=payload.note,
            backend=payload.backend,
        )
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/api/versions/{version_id}/rollback")
def rollback_version_route(
    version_id: str,
    user: OperationsActor,
    payload: VersionRollbackRequest | None = Body(default=None),
) -> dict[str, Any]:
    payload = payload or VersionRollbackRequest()
    try:
        return rollback_version(
            _store(),
            version_id,
            actor=_actor(user),
            evaluation_run_id=payload.evaluation_run_id,
            note=payload.note,
            backend=payload.backend,
        )
    except Exception as exc:
        raise _http_error(exc) from exc


@router.get("/api/version-experiments")
def get_version_experiments(_user: AuthUser) -> dict[str, Any]:
    return list_experiments(_store())


@router.post("/api/version-experiments")
def create_version_experiment_route(
    payload: ExperimentCreateRequest,
    user: OperationsActor,
) -> dict[str, Any]:
    try:
        experiment = create_experiment(
            _store(),
            name=payload.name,
            baseline_version_id=payload.baseline_version_id,
            candidate_version_id=payload.candidate_version_id,
            traffic_percent=payload.traffic_percent,
            actor=_actor(user),
            description=payload.description,
        )
    except Exception as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "item": experiment, "experiment": experiment}


@router.post("/api/version-experiments/{experiment_id}/assign")
def assign_version_experiment_route(
    experiment_id: str,
    payload: ExperimentAssignRequest,
    user: OperationsActor,
) -> dict[str, Any]:
    try:
        assignment = assign_experiment(
            _store(),
            experiment_id,
            case_id=payload.case_id,
            actor=_actor(user),
        )
    except Exception as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "assignment": assignment, **assignment}


@router.post("/api/version-experiments/{experiment_id}/stop")
def stop_version_experiment_route(
    experiment_id: str,
    user: OperationsActor,
    payload: ExperimentDecisionRequest | None = Body(default=None),
) -> dict[str, Any]:
    payload = payload or ExperimentDecisionRequest()
    try:
        experiment = stop_experiment(
            _store(),
            experiment_id,
            actor=_actor(user),
            reason=payload.reason,
        )
    except Exception as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "item": experiment, "experiment": experiment}


@router.post("/api/version-experiments/{experiment_id}/promote")
def promote_version_experiment_route(
    experiment_id: str,
    user: OperationsActor,
    payload: ExperimentDecisionRequest | None = Body(default=None),
) -> dict[str, Any]:
    payload = payload or ExperimentDecisionRequest()
    try:
        return promote_experiment(
            _store(),
            experiment_id,
            actor=_actor(user),
            note=payload.note,
        )
    except Exception as exc:
        raise _http_error(exc) from exc


@router.get("/api/prompt-optimizations")
def get_prompt_optimizations(_user: AuthUser) -> dict[str, Any]:
    return list_prompt_optimizations(_store())


@router.post("/api/prompt-optimizations")
def create_prompt_optimization_route(
    payload: PromptOptimizationCreateRequest,
    user: OperationsActor,
) -> dict[str, Any]:
    try:
        item = create_prompt_optimization(
            _store(),
            actor=_actor(user),
            evaluation_run_id=payload.eval_run_id,
            title=payload.title,
            change_summary=payload.change_summary,
            failure_samples=payload.failure_samples,
        )
    except Exception as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "item": item, "optimization": item}


@router.get("/api/prompt-optimizations/{optimization_id}")
def get_prompt_optimization_route(
    optimization_id: str,
    _user: AuthUser,
) -> dict[str, Any]:
    try:
        item = get_prompt_optimization(_store(), optimization_id)
    except Exception as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "item": item, "optimization": item}


@router.get("/api/prompt-optimizations/{optimization_id}/report")
def get_prompt_optimization_report_route(
    optimization_id: str,
    _user: AuthUser,
) -> dict[str, Any]:
    try:
        return get_prompt_optimization_report(_store(), optimization_id)
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/api/prompt-optimizations/{optimization_id}/compare")
def compare_prompt_optimization_route(
    optimization_id: str,
    user: OperationsActor,
    payload: PromptOptimizationCompareRequest | None = Body(default=None),
) -> dict[str, Any]:
    payload = payload or PromptOptimizationCompareRequest()
    store = _store()
    try:
        item = compare_prompt_optimization(
            store,
            optimization_id,
            actor=_actor(user),
            run=payload.run,
            mode=payload.mode,
            case_ids=payload.case_ids,
            evaluator=_evaluator(store),
        )
    except Exception as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "item": item, "optimization": item}


@router.post("/api/prompt-optimizations/{optimization_id}/approve")
def approve_prompt_optimization_route(
    optimization_id: str,
    payload: PromptOptimizationApproveRequest,
    user: OperationsActor,
) -> dict[str, Any]:
    try:
        item = approve_prompt_optimization(
            _store(),
            optimization_id,
            actor=_actor(user),
            decision=payload.decision,
            note=payload.note,
        )
    except Exception as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "item": item, "optimization": item}


@router.post("/api/prompt-optimizations/{optimization_id}/publish")
def publish_prompt_optimization_route(
    optimization_id: str,
    user: OperationsActor,
    payload: PromptOptimizationPublishRequest | None = Body(default=None),
) -> dict[str, Any]:
    payload = payload or PromptOptimizationPublishRequest()
    store = _store()
    try:
        return publish_prompt_optimization(
            store,
            optimization_id,
            actor=_actor(user),
            evaluation_run_id=payload.evaluation_run_id,
            run_regression=payload.run_regression,
            mode=payload.mode,
            note=payload.note,
            evaluator=_evaluator(store),
        )
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/api/agent/run")
def run_agent(payload: AgentRunRequest, user: OperationsActor) -> dict[str, Any]:
    store = _store()
    try:
        overrides = dict(payload.runtime_overrides or {})
        assignment: dict[str, Any] | None = None
        if payload.experiment_id:
            case_id = payload.case_id or payload.case_context.get("case_id")
            if not case_id:
                raise ValueError("case_id is required when running a version experiment")
            assignment = assign_experiment(
                store,
                payload.experiment_id,
                case_id=str(case_id),
                actor=_actor(user),
            )
            overrides[assignment["resource_type"]] = {
                "id": assignment["version_id"],
            }
        runtime = resolve_runtime_versions(store, overrides=overrides)
        gateway = ModelGateway(
            mode=payload.mode,
            store=store,
            **_gateway_config(store, runtime_versions=runtime),
        )
        orchestrator = MultiAgentOrchestrator(
            store,
            gateway=gateway,
            runtime_versions=runtime,
            runtime_overrides=overrides,
        )
        result = orchestrator.run(
            case_context=payload.case_context,
            input_text=payload.input,
            messages=payload.messages,
            mode=payload.mode,
            prompt_id=payload.prompt_id,
            case_id=payload.case_id,
            customer_id=payload.customer_id,
            dry_run=payload.dry_run,
            execute=False,
            role="operator",
        )
        if assignment is not None:
            result["experiment"] = assignment
            result["experiment_id"] = assignment["experiment_id"]
        return result
    except Exception as exc:
        raise _http_error(exc) from exc


@router.get("/api/agent/traces")
def get_agent_traces(
    _user: AuthUser,
    case_id: str | None = Query(default=None, max_length=128),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    traces = TraceRepository(_store()).list(limit=limit)
    if case_id:
        traces = [item for item in traces if item.get("case_id") == case_id]
    return {"items": traces, "traces": traces, "total": len(traces)}


@router.get("/api/agent/traces/{trace_id}")
def get_agent_trace(trace_id: str, _user: AuthUser) -> dict[str, Any]:
    try:
        return TraceRepository(_store()).get(trace_id)
    except KeyError as exc:
        raise _http_error(exc) from exc


@router.get("/api/agent/alerts")
def get_agent_alerts(
    _user: AuthUser,
    status: str | None = Query(default=None),
    alert_type: str | None = Query(default=None),
    case_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    service = AlertService(_store())
    items = service.list(
        status=status,
        alert_type=alert_type,
        case_id=case_id,
        limit=limit,
    )
    return {
        "items": items,
        "alerts": items,
        "total": len(items),
        "open_count": sum(1 for item in items if item.get("status") == "open"),
    }


@router.post("/api/agent/alerts/{alert_id}/ack")
def ack_agent_alert(
    alert_id: str,
    user: OperationsActor,
    payload: AlertAckRequest | None = Body(default=None),
) -> dict[str, Any]:
    try:
        alert = AlertService(_store()).ack(
            alert_id,
            actor=_actor(user),
            note=payload.note if payload else "",
        )
    except KeyError as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "item": alert, "alert": alert}


@router.get("/api/mcp/tools")
def get_mcp_tools(_user: AuthUser) -> dict[str, Any]:
    registry = ToolRegistry(_store())
    all_tools = registry.list(mcp=False)
    mcp_tools = [
        item
        for item in all_tools
        if item.get("read_only") is True and item.get("mcp_exposed") is True
    ]
    return {
        "items": all_tools,
        "tools": registry.list(mcp=True),
        "mcp_tools": mcp_tools,
        "mcp_schemas": registry.list(mcp=True),
        "total": len(all_tools),
        "mcp_count": len(mcp_tools),
        "tool_schema_version": registry.version,
    }


@router.get("/api/mcp/audit")
def get_mcp_audit(
    _user: AuthUser,
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    audit = list(_store().read().get("mcp_audit") or [])
    audit.reverse()
    items = audit[:limit]
    return {"items": items, "audit": items, "total": len(audit)}


@router.post("/mcp")
async def mcp_endpoint(request: Request) -> Response:
    raw_body = await request.body()
    if len(raw_body) > 256 * 1024:
        return JSONResponse(
            status_code=413,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Request payload too large"},
            },
        )
    headers = {key.lower(): value for key, value in request.headers.items()}
    server = McpServer(_store())
    status_code, payload = server.handle_json(
        raw_body,
        headers=headers,
        transport="http",
        client_id=headers.get("x-mcp-client"),
    )
    response_headers = {"Cache-Control": "no-store"}
    if status_code == 401:
        response_headers["WWW-Authenticate"] = "Bearer"
    if payload is None:
        return Response(status_code=status_code, headers=response_headers)
    return JSONResponse(
        status_code=status_code,
        content=payload,
        headers=response_headers,
    )
