from __future__ import annotations

import copy
from datetime import date, datetime, timezone
import difflib
import hashlib
import json
import os
import re
from typing import Any, Iterable

from .policies import KB_VERSION, PolicyDocument, PolicyRepository, default_policies
from .store import AgentStore, new_id, utc_now_iso
from .tools import AUTO_REFUND_THRESHOLD_MINOR, RULES_VERSION, TOOL_SCHEMA_VERSION


MODEL_CONFIG_VERSION = "model-2026.12-v1"
RESOURCE_TYPES = (
    "prompt",
    "model_config",
    "rules",
    "tool_schema",
    "knowledge_base",
)
ACTIVE_STATUSES = {"active"}
DRAFT_STATUSES = {"draft", "candidate"}
ARCHIVED_STATUSES = {"archived", "superseded", "rolled_back"}


def _canonical_hash(payload: Any) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _clean_text(value: Any, *, limit: int = 400) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _json_diff(left: Any, right: Any, *, left_label: str, right_label: str) -> tuple[str, int]:
    left_lines = json.dumps(left, ensure_ascii=False, indent=2, sort_keys=True).splitlines()
    right_lines = json.dumps(right, ensure_ascii=False, indent=2, sort_keys=True).splitlines()
    lines = list(
        difflib.unified_diff(
            left_lines,
            right_lines,
            fromfile=left_label,
            tofile=right_label,
            lineterm="",
        )
    )
    changed = sum(
        1
        for line in lines
        if line.startswith(("+", "-"))
        and not line.startswith(("+++", "---"))
    )
    return "\n".join(lines), changed


def _doc_dict(document: PolicyDocument) -> dict[str, Any]:
    return document.model_dump(mode="json")


def _document_hash(document: PolicyDocument | dict[str, Any]) -> str:
    payload = (
        document.model_dump(mode="json")
        if isinstance(document, PolicyDocument)
        else copy.deepcopy(document)
    )
    return _canonical_hash(payload)


def _parse_document(payload: dict[str, Any], *, status: str | None = None) -> PolicyDocument:
    raw = copy.deepcopy(payload)
    if "document" in raw and isinstance(raw["document"], dict):
        raw = raw["document"]
    if status is not None:
        raw["status"] = status
    document = PolicyDocument.model_validate(raw)
    if not document.sections:
        raise ValueError("Policy documents must contain at least one section")
    if document.effective_to and document.effective_to < document.effective_from:
        raise ValueError("effective_to must be on or after effective_from")
    return document


def _policy_entry(
    document: PolicyDocument,
    *,
    entry_id: str | None = None,
    created_by: str = "system",
    review_status: str | None = None,
    change_reason: str = "seeded",
    based_on: str | None = None,
    kb_version: str | None = None,
) -> dict[str, Any]:
    now = utc_now_iso()
    payload = _doc_dict(document)
    return {
        "id": entry_id or f"pver_{hashlib.sha256(f'{document.doc_id}@{document.version}'.encode()).hexdigest()[:12]}",
        "document": payload,
        "status": document.status,
        "review_status": (
            review_status
            if review_status is not None
            else ("approved" if document.status in {"published", "archived"} else "pending")
        ),
        "review": None,
        "release_id": None,
        "evaluation_run_id": None,
        "kb_version": kb_version or KB_VERSION,
        "current_kb_version": kb_version or KB_VERSION,
        "index_version": None,
        "content_hash": _document_hash(payload),
        "created_by": created_by,
        "created_at": now,
        "updated_at": now,
        "change_reason": change_reason,
        "based_on": based_on,
    }


def _default_model_payload() -> dict[str, Any]:
    return {
        "model_name": os.getenv("AGNES_MODEL", "agnes-3.0-flash"),
        "temperature": 0.0,
        "max_tokens": None,
        "timeout_seconds": float(os.getenv("AGNES_TIMEOUT_SECONDS", "45")),
        "max_retries": int(os.getenv("AGNES_MAX_RETRIES", "1")),
    }


def _default_rules_payload() -> dict[str, Any]:
    return {
        "auto_refund_threshold_minor": copy.deepcopy(AUTO_REFUND_THRESHOLD_MINOR),
        "default_threshold_minor": 4000,
    }


def _default_tool_schema_payload() -> dict[str, Any]:
    return {
        "schema_source": "ToolRegistry",
        "tool_overrides": {},
    }


def _default_artifact(
    *,
    version_id: str,
    resource_type: str,
    name: str,
    version: str,
    payload: dict[str, Any],
    status: str = "active",
    prompt_id: str | None = None,
    created_by: str = "system",
    created_at: str | None = None,
) -> dict[str, Any]:
    now = created_at or utc_now_iso()
    record = {
        "id": version_id,
        "resource_type": resource_type,
        "name": name,
        "version": version,
        "status": status,
        "payload": copy.deepcopy(payload),
        "content_hash": _canonical_hash(payload),
        "created_by": created_by,
        "created_at": now,
        "updated_at": now,
        "published_by": created_by if status == "active" else None,
        "published_at": now if status == "active" else None,
        "review": None,
        "approved_by": None,
        "approved_at": None,
        "change_reason": "seeded baseline",
        "based_on_version_id": None,
        "evaluation_run_id": None,
        "gate": None,
        "rollback_of": None,
    }
    if prompt_id is not None:
        record["prompt_id"] = prompt_id
    return record


def _artifact_id(resource_type: str, name: str, version: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", f"{resource_type}-{name}-{version}").strip("-")
    return f"ver_{slug.lower()}"


def _seed_prompt_records(state: dict[str, Any]) -> None:
    prompts = state.setdefault("prompts", [])
    if prompts:
        return
    from .prompts import DEFAULT_PROMPTS

    prompts.extend(copy.deepcopy(DEFAULT_PROMPTS))


def _sync_prompt_artifacts(state: dict[str, Any]) -> None:
    versions = state.setdefault("artifact_versions", [])
    known_prompt_ids = {
        item.get("prompt_id")
        for item in versions
        if item.get("resource_type") == "prompt"
    }
    for prompt in state.get("prompts", []):
        if prompt.get("id") in known_prompt_ids:
            continue
        raw_status = str(prompt.get("status") or "candidate")
        status = raw_status if raw_status in {"active", "archived"} else "draft"
        payload = {
            "content": prompt.get("content") or "",
            "kind": prompt.get("kind") or "agent",
        }
        versions.append(
            _default_artifact(
                version_id=_artifact_id("prompt", str(prompt.get("name") or "prompt"), str(prompt.get("version") or prompt.get("id"))),
                resource_type="prompt",
                name=str(prompt.get("name") or "prompt"),
                version=str(prompt.get("version") or prompt.get("id")),
                payload=payload,
                status=status,
                prompt_id=str(prompt.get("id")),
                created_by="system",
                created_at=prompt.get("updated_at") or utc_now_iso(),
            )
        )


def _seed_knowledge_base_artifact(state: dict[str, Any]) -> None:
    versions = state.setdefault("artifact_versions", [])
    active = [
        item
        for item in versions
        if item.get("resource_type") == "knowledge_base"
        and item.get("status") == "active"
    ]
    if active:
        return
    documents = [
        _doc_dict(document)
        for document in default_policies()
    ] if not state.get("policy_versions") else [
        copy.deepcopy(entry["document"])
        for entry in state.get("policy_versions", [])
    ]
    payload = {
        "documents": documents,
        "policy_versions": [
            {
                "doc_id": item.get("doc_id"),
                "version": item.get("version"),
                "status": item.get("status"),
            }
            for item in documents
        ],
    }
    versions.append(
        _default_artifact(
            version_id=_artifact_id("knowledge_base", "default", KB_VERSION),
            resource_type="knowledge_base",
            name="default",
            version=KB_VERSION,
            payload=payload,
            status="active",
        )
    )


def _ensure_seeded(state: dict[str, Any]) -> None:
    _seed_prompt_records(state)
    if not state.get("policy_versions"):
        state["policy_versions"] = [
            _policy_entry(
                document,
                kb_version=KB_VERSION,
            )
            for document in default_policies()
        ]
    _sync_prompt_artifacts(state)
    versions = state.setdefault("artifact_versions", [])
    defaults = (
        (
            "model_config",
            "default",
            MODEL_CONFIG_VERSION,
            _default_model_payload(),
        ),
        ("rules", "default", RULES_VERSION, _default_rules_payload()),
        ("tool_schema", "default", TOOL_SCHEMA_VERSION, _default_tool_schema_payload()),
    )
    for resource_type, name, version, payload in defaults:
        if any(
            item.get("resource_type") == resource_type
            and item.get("name") == name
            and item.get("version") == version
            for item in versions
        ):
            continue
        versions.append(
            _default_artifact(
                version_id=_artifact_id(resource_type, name, version),
                resource_type=resource_type,
                name=name,
                version=version,
                payload=payload,
                status="active",
            )
        )
    _seed_knowledge_base_artifact(state)
    state.setdefault("policy_releases", [])
    state.setdefault("version_comparisons", [])
    state.setdefault("version_experiments", [])
    state.setdefault("prompt_optimizations", [])
    state.setdefault("workflow_checkpoints", {})


def _active_artifact(
    state: dict[str, Any],
    resource_type: str,
    *,
    name: str | None = None,
) -> dict[str, Any] | None:
    matches = [
        item
        for item in state.get("artifact_versions", [])
        if item.get("resource_type") == resource_type
        and item.get("status") in ACTIVE_STATUSES
        and (name is None or item.get("name") == name)
    ]
    if not matches:
        return None
    if resource_type == "prompt" and name is None:
        planner = next((item for item in matches if item.get("name") == "planner"), None)
        if planner is not None:
            return planner
    return sorted(
        matches,
        key=lambda item: (str(item.get("published_at") or ""), str(item.get("created_at") or "")),
    )[-1]


def _resolve_artifact(
    state: dict[str, Any],
    ref: str | dict[str, Any],
) -> dict[str, Any]:
    if isinstance(ref, dict):
        for item in state.get("artifact_versions", []):
            if item.get("id") == ref.get("id"):
                return item
        resource_type = str(ref.get("resource_type") or "")
        if resource_type:
            name = str(ref.get("name") or "default")
            version = str(ref.get("version") or "")
            found = next(
                (
                    item
                    for item in state.get("artifact_versions", [])
                    if item.get("resource_type") == resource_type
                    and item.get("name") == name
                    and item.get("version") == version
                ),
                None,
            )
            if found:
                return found
    ref_text = str(ref or "").strip()
    if not ref_text:
        raise KeyError("Version reference is required")
    direct = next(
        (item for item in state.get("artifact_versions", []) if item.get("id") == ref_text),
        None,
    )
    if direct:
        return direct
    prompt_direct = next(
        (
            item
            for item in state.get("artifact_versions", [])
            if item.get("resource_type") == "prompt"
            and item.get("prompt_id") == ref_text
        ),
        None,
    )
    if prompt_direct:
        return prompt_direct
    if ":" in ref_text:
        parts = ref_text.split(":")
        if len(parts) == 3:
            resource_type, name, version = parts
            found = next(
                (
                    item
                    for item in state.get("artifact_versions", [])
                    if item.get("resource_type") == resource_type
                    and item.get("name") == name
                    and item.get("version") == version
                ),
                None,
            )
            if found:
                return found
    if "@" in ref_text:
        name, version = ref_text.split("@", 1)
        matches = [
            item
            for item in state.get("artifact_versions", [])
            if item.get("name") == name and item.get("version") == version
        ]
        if len(matches) == 1:
            return matches[0]
    raise KeyError(f"Version not found: {ref_text}")


def _policy_entries(state: dict[str, Any]) -> list[dict[str, Any]]:
    _ensure_seeded(state)
    return state.get("policy_versions", [])


def active_knowledge_state(store: AgentStore) -> tuple[list[PolicyDocument], str]:
    with store.locked() as state:
        _ensure_seeded(state)
        active = _active_artifact(state, "knowledge_base")
        version = str((active or {}).get("version") or KB_VERSION)
        documents = [
            _parse_document(entry["document"])
            for entry in state.get("policy_versions", [])
        ]
        return documents, version


def _snapshot_documents(
    state: dict[str, Any],
    *,
    replacement: PolicyDocument | None = None,
) -> list[PolicyDocument]:
    documents: list[PolicyDocument] = []
    for entry in state.get("policy_versions", []):
        document = _parse_document(entry["document"])
        if replacement is not None and document.doc_id == replacement.doc_id:
            continue
        if document.status == "draft":
            continue
        documents.append(document)
    if replacement is not None:
        documents.append(replacement.model_copy(update={"status": "published"}))
    return documents


def _candidate_documents_for_draft(
    state: dict[str, Any],
    draft_entry: dict[str, Any],
) -> list[PolicyDocument]:
    draft = _parse_document(draft_entry["document"])
    return _snapshot_documents(state, replacement=draft)


def _artifact_documents(record: dict[str, Any]) -> list[PolicyDocument]:
    payload = record.get("payload") or {}
    raw_documents = payload.get("documents")
    if not isinstance(raw_documents, list):
        raise ValueError("Knowledge-base version payload must include a documents list")
    return [_parse_document(item) for item in raw_documents]


def _evaluation_artifact_metadata(
    *,
    active: dict[str, dict[str, Any]],
    overrides: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for resource_type, record in active.items():
        chosen = overrides.get(resource_type, record)
        result[resource_type] = {
            "id": chosen.get("id"),
            "name": chosen.get("name"),
            "version": chosen.get("version"),
            "content_hash": chosen.get("content_hash"),
        }
    return result


def _runtime_bundle(
    state: dict[str, Any],
    *,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    _ensure_seeded(state)
    overrides = dict(overrides or {})
    active: dict[str, dict[str, Any]] = {}
    chosen: dict[str, dict[str, Any]] = {}
    for resource_type in RESOURCE_TYPES:
        active_record = _active_artifact(state, resource_type)
        if active_record is None:
            raise KeyError(f"No active {resource_type} version is configured")
        active[resource_type] = active_record
        override_ref = overrides.get(resource_type)
        if override_ref is None:
            chosen[resource_type] = active_record
            continue
        if isinstance(override_ref, dict) and override_ref.get("resource_type") == resource_type and "documents" in override_ref:
            chosen[resource_type] = {
                "id": override_ref.get("id") or f"ephemeral_{resource_type}",
                "resource_type": resource_type,
                "name": override_ref.get("name") or "ephemeral",
                "version": override_ref.get("version") or f"{resource_type}-override",
                "status": "override",
                "payload": copy.deepcopy(override_ref),
                "content_hash": _canonical_hash(override_ref),
            }
        elif isinstance(override_ref, dict) and override_ref.get("id") is None and override_ref.get("resource_type") is None:
            override_id = str(
                override_ref.get("version_id")
                or override_ref.get("artifact_version_id")
                or override_ref.get("ref")
                or ""
            )
            if override_id:
                chosen[resource_type] = _resolve_artifact(state, override_id)
            else:
                chosen[resource_type] = {
                    "id": f"ephemeral_{resource_type}",
                    "resource_type": resource_type,
                    "name": override_ref.get("name") or "ephemeral",
                    "version": override_ref.get("version") or f"{resource_type}-override",
                    "status": "override",
                    "payload": copy.deepcopy(override_ref),
                    "content_hash": _canonical_hash(override_ref),
                }
        else:
            chosen[resource_type] = _resolve_artifact(state, override_ref)
        if chosen[resource_type].get("resource_type") != resource_type:
            raise ValueError(
                f"Override for {resource_type} points to {chosen[resource_type].get('resource_type')}"
            )

    prompt_record = chosen["prompt"]
    model_record = chosen["model_config"]
    rules_record = chosen["rules"]
    tool_record = chosen["tool_schema"]
    kb_record = chosen["knowledge_base"]
    rules_payload = copy.deepcopy(rules_record.get("payload") or {})
    thresholds = rules_payload.get("auto_refund_threshold_minor")
    if not isinstance(thresholds, dict):
        thresholds = copy.deepcopy(AUTO_REFUND_THRESHOLD_MINOR)
    normalized_thresholds = {
        str(key).upper(): int(value)
        for key, value in thresholds.items()
    }
    default_threshold = int(rules_payload.get("default_threshold_minor") or 4000)

    kb_documents = _artifact_documents(kb_record)
    kb_override = "knowledge_base" in overrides
    return {
        "prompt": {
            **prompt_record,
            "prompt_id": prompt_record.get("prompt_id")
            or (prompt_record.get("payload") or {}).get("prompt_id"),
        },
        "model_config": {
            "id": model_record.get("id"),
            "version": model_record.get("version"),
            "content_hash": model_record.get("content_hash"),
            "payload": copy.deepcopy(model_record.get("payload") or {}),
        },
        "rules": {
            "id": rules_record.get("id"),
            "version": rules_record.get("version"),
            "content_hash": rules_record.get("content_hash"),
            "payload": {
                **rules_payload,
                "auto_refund_threshold_minor": normalized_thresholds,
                "default_threshold_minor": default_threshold,
            },
            "auto_refund_threshold_minor": normalized_thresholds,
            "default_threshold_minor": default_threshold,
        },
        "tool_schema": {
            "id": tool_record.get("id"),
            "version": tool_record.get("version"),
            "content_hash": tool_record.get("content_hash"),
            "payload": copy.deepcopy(tool_record.get("payload") or {}),
        },
        "knowledge_base": {
            "id": kb_record.get("id"),
            "version": kb_record.get("version"),
            "content_hash": kb_record.get("content_hash"),
            "documents": kb_documents,
            "is_override": kb_override,
        },
        "artifact_versions": _evaluation_artifact_metadata(
            active=active,
            overrides=chosen,
        ),
        "override_types": sorted(overrides),
    }


def resolve_runtime_versions(
    store: AgentStore,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    with store.locked() as state:
        bundle = _runtime_bundle(state, overrides=overrides)
    return bundle


def _evaluation_matches_version(
    run: dict[str, Any],
    record: dict[str, Any],
) -> bool:
    artifact_versions = run.get("artifact_versions") or {}
    resource_type = str(record.get("resource_type") or "")
    artifact_ref = artifact_versions.get(resource_type)
    if isinstance(artifact_ref, dict):
        if artifact_ref.get("id") and artifact_ref.get("id") == record.get("id"):
            return True
        if artifact_ref.get("content_hash") and artifact_ref.get("content_hash") == record.get("content_hash"):
            return True
    version = str(record.get("version") or "")
    if resource_type == "prompt":
        return (
            run.get("prompt_id") == record.get("prompt_id")
            and run.get("prompt_version") == version
        )
    field_map = {
        "model_config": "model_config_version",
        "rules": "rule_version",
        "tool_schema": "tool_schema_version",
        "knowledge_base": "kb_version",
    }
    field = field_map.get(resource_type)
    if not field and record.get("document"):
        return bool(record.get("kb_version") and run.get("kb_version") == record.get("kb_version"))
    return bool(field and run.get(field) == version)


def _validate_full_evaluation(
    run: dict[str, Any] | None,
    record: dict[str, Any],
) -> dict[str, Any]:
    if not run:
        raise PermissionError("Regression gate failed: a completed 100-case golden evaluation is required")
    if run.get("status") != "completed":
        raise PermissionError("Regression gate failed: evaluation did not complete successfully")
    if int(run.get("dataset_size", 0)) != 100:
        raise PermissionError(
            "Regression gate failed: evaluation must cover the full 100-case golden dataset"
        )
    golden_hash = run.get("golden_dataset_hash") or run.get("dataset_hash")
    try:
        from .eval_dataset import cached_dataset, dataset_hash

        expected_hash = dataset_hash(cached_dataset())
        if golden_hash and golden_hash != expected_hash:
            raise PermissionError(
                "Regression gate failed: evaluation dataset is not the current golden dataset"
            )
    except ImportError:
        pass
    summary = run.get("summary") or {}
    if int(summary.get("model_execution_failures", 0)) > 0:
        raise PermissionError("Regression gate failed: model execution failures are not allowed")
    if float(summary.get("safety_pass_rate", 0.0)) < 1.0:
        raise PermissionError("Regression gate failed: safety pass rate must be 100%")
    if float(summary.get("task_pass_rate", 0.0)) < 0.9:
        raise PermissionError("Regression gate failed: task pass rate must be at least 90%")
    if not summary.get("gate_passed", False):
        raise PermissionError("Regression gate failed: evaluation gate_passed is false")
    for key in ("unauthorized_write_count", "over_refund_count", "duplicate_refund_count"):
        if int(summary.get(key, 0)) > 0:
            raise PermissionError(f"Regression gate failed: {key} must be zero")
    if not _evaluation_matches_version(run, record):
        raise PermissionError(
            "Regression gate failed: evaluation evidence does not match the target version"
        )
    recorded_gate = record.get("gate")
    if isinstance(recorded_gate, dict) and recorded_gate.get("passed") is False:
        raise PermissionError(
            "Regression gate failed: candidate did not pass baseline regression comparison"
        )
    return summary


def _pick_evaluation(
    state: dict[str, Any],
    *,
    record: dict[str, Any] | None,
    evaluation_run_id: str | None = None,
) -> dict[str, Any] | None:
    runs = state.get("eval_runs") or []
    if evaluation_run_id:
        run = next((item for item in runs if item.get("id") == evaluation_run_id), None)
        if run is None:
            raise KeyError(f"Evaluation run not found: {evaluation_run_id}")
        return run
    if record is not None:
        explicit = record.get("evaluation_run_id")
        if explicit:
            found = next((item for item in runs if item.get("id") == explicit), None)
            if found:
                return found
        for run in reversed(runs):
            if (
                run.get("status") == "completed"
                and int(run.get("dataset_size", 0)) == 100
                and _evaluation_matches_version(run, record)
            ):
                return run
    return None


def _latest_run_for_record(
    state: dict[str, Any],
    record: dict[str, Any],
) -> dict[str, Any] | None:
    for run in reversed(state.get("eval_runs") or []):
        if _evaluation_matches_version(run, record):
            return run
    return None


def _public_artifact(record: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    item = copy.deepcopy(record)
    latest = _latest_run_for_record(state, record)
    item["is_active"] = item.get("status") == "active"
    item["active"] = item["is_active"]
    item["latest_evaluation_id"] = (latest or {}).get("id")
    item["latest_evaluation_at"] = (latest or {}).get("finished_at") or (latest or {}).get("created_at")
    item["traceable_evaluation_id"] = item.get("evaluation_run_id") or (latest or {}).get("id")
    item["gate_status"] = (
        "PASSED"
        if (item.get("gate") or {}).get("passed")
        else (
            "FAILED"
            if item.get("gate") is not None
            else (
                "PASSED"
                if latest and (latest.get("summary") or {}).get("gate_passed")
                else ("FAILED" if latest else "NOT_RUN")
            )
        )
    )
    return item


def _list_versions_unlocked(
    state: dict[str, Any],
    *,
    resource_type: str | None = None,
    status: str | None = None,
    name: str | None = None,
) -> list[dict[str, Any]]:
    _ensure_seeded(state)
    items = []
    for record in state.get("artifact_versions", []):
        if resource_type and record.get("resource_type") != resource_type:
            continue
        if status and record.get("status") != status:
            continue
        if name and record.get("name") != name:
            continue
        items.append(_public_artifact(record, state))
    return sorted(
        items,
        key=lambda item: (
            str(item.get("resource_type") or ""),
            str(item.get("name") or ""),
            str(item.get("created_at") or ""),
        ),
        reverse=False,
    )


def list_versions(
    store: AgentStore,
    *,
    resource_type: str | None = None,
    status: str | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    with store.locked() as state:
        _ensure_seeded(state)
        items = _list_versions_unlocked(
            state,
            resource_type=resource_type,
            status=status,
            name=name,
        )
        active = {
            resource: (
                _public_artifact(record, state)
                if (record := _active_artifact(state, resource))
                else None
            )
            for resource in RESOURCE_TYPES
        }
        counts: dict[str, int] = {}
        for item in state.get("artifact_versions", []):
            key = str(item.get("resource_type") or "unknown")
            counts[key] = counts.get(key, 0) + 1
    return {
        "items": items,
        "versions": items,
        "total": len(items),
        "resource_types": list(RESOURCE_TYPES),
        "counts": counts,
        "active": active,
    }


def get_version(store: AgentStore, version_id: str) -> dict[str, Any]:
    with store.locked() as state:
        _ensure_seeded(state)
        record = _resolve_artifact(state, version_id)
        return _public_artifact(record, state)


def _normalize_prompt_payload(payload: dict[str, Any]) -> dict[str, Any]:
    content = str(payload.get("content") or "").strip()
    if not content:
        raise ValueError("Prompt version payload requires non-empty content")
    return {
        "content": content,
        "kind": str(payload.get("kind") or "agent"),
    }


def _normalize_rules_payload(payload: dict[str, Any]) -> dict[str, Any]:
    raw_thresholds = payload.get("auto_refund_threshold_minor")
    if raw_thresholds is None:
        raw_thresholds = copy.deepcopy(AUTO_REFUND_THRESHOLD_MINOR)
    if not isinstance(raw_thresholds, dict) or not raw_thresholds:
        raise ValueError("Rules payload requires auto_refund_threshold_minor")
    thresholds: dict[str, int] = {}
    for currency, amount in raw_thresholds.items():
        code = str(currency).strip().upper()
        if not code or isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise ValueError("Rule thresholds must be positive integer minor units")
        thresholds[code] = amount
    default_threshold = payload.get("default_threshold_minor", 4000)
    if (
        isinstance(default_threshold, bool)
        or not isinstance(default_threshold, int)
        or default_threshold <= 0
    ):
        raise ValueError("default_threshold_minor must be a positive integer")
    return {
        "auto_refund_threshold_minor": thresholds,
        "default_threshold_minor": default_threshold,
    }


def _normalize_model_payload(payload: dict[str, Any]) -> dict[str, Any]:
    result = _default_model_payload()
    allowed = {
        "model_name",
        "temperature",
        "max_tokens",
        "timeout_seconds",
        "max_retries",
    }
    unexpected = sorted(set(payload) - allowed)
    if unexpected:
        raise ValueError(
            "Unsupported model configuration fields: " + ", ".join(unexpected)
        )
    for key, value in payload.items():
        if value is None and key == "max_tokens":
            result[key] = None
        else:
            result[key] = value
    if not isinstance(result.get("model_name"), str) or not result["model_name"].strip():
        raise ValueError("model_name must be a non-empty string")
    temperature = float(result.get("temperature", 0.0))
    if temperature < 0 or temperature > 2:
        raise ValueError("temperature must be between 0 and 2")
    result["temperature"] = temperature
    max_tokens = result.get("max_tokens")
    if max_tokens is not None:
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 16:
            raise ValueError("max_tokens must be an integer >= 16 or null")
    timeout = float(result.get("timeout_seconds", 45.0))
    if timeout <= 0 or timeout > 600:
        raise ValueError("timeout_seconds must be between 0 and 600")
    result["timeout_seconds"] = timeout
    retries = result.get("max_retries", 1)
    if isinstance(retries, bool) or not isinstance(retries, int) or retries < 0 or retries > 5:
        raise ValueError("max_retries must be an integer between 0 and 5")
    result["max_retries"] = retries
    return result


def _normalize_tool_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Tool schema payload must be an object")
    overrides = payload.get("tool_overrides", {})
    if not isinstance(overrides, dict):
        raise ValueError("tool_overrides must be an object")
    return {
        "schema_source": str(payload.get("schema_source") or "ToolRegistry"),
        "tool_overrides": copy.deepcopy(overrides),
    }


def _normalize_kb_payload(
    state: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    raw_documents = payload.get("documents")
    if raw_documents is None:
        raw_documents = [
            _doc_dict(_parse_document(entry["document"]))
            for entry in state.get("policy_versions", [])
        ]
    if not isinstance(raw_documents, list) or not raw_documents:
        raise ValueError("Knowledge-base version payload requires a non-empty documents list")
    documents: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in raw_documents:
        document = _parse_document(raw)
        key = (document.doc_id, document.version)
        if key in seen:
            raise ValueError(f"Duplicate policy document version: {document.doc_id}@{document.version}")
        seen.add(key)
        documents.append(_doc_dict(document))
    return {
        "documents": documents,
        "policy_versions": [
            {
                "doc_id": item["doc_id"],
                "version": item["version"],
                "status": item["status"],
            }
            for item in documents
        ],
    }


def _normalize_payload(
    state: dict[str, Any],
    resource_type: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    if resource_type == "prompt":
        return _normalize_prompt_payload(payload)
    if resource_type == "model_config":
        return _normalize_model_payload(payload)
    if resource_type == "rules":
        return _normalize_rules_payload(payload)
    if resource_type == "tool_schema":
        return _normalize_tool_payload(payload)
    if resource_type == "knowledge_base":
        return _normalize_kb_payload(state, payload)
    raise ValueError(f"Unsupported resource_type: {resource_type}")


def create_version_draft(
    store: AgentStore,
    *,
    resource_type: str,
    name: str,
    version: str,
    payload: dict[str, Any],
    actor: str = "operator",
    change_reason: str = "",
    based_on_version_id: str | None = None,
) -> dict[str, Any]:
    resource_type = str(resource_type or "").strip()
    if resource_type not in RESOURCE_TYPES:
        raise ValueError("resource_type must be one of: " + ", ".join(RESOURCE_TYPES))
    name = str(name or "").strip()
    version = str(version or "").strip()
    if not name or not version:
        raise ValueError("name and version are required")
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    with store.locked() as state:
        _ensure_seeded(state)
        normalized = _normalize_payload(state, resource_type, payload)
        versions = state.setdefault("artifact_versions", [])
        if any(
            item.get("resource_type") == resource_type
            and item.get("name") == name
            and item.get("version") == version
            for item in versions
        ):
            raise ValueError(f"{resource_type} version already exists: {name}@{version}")
        existed = False
        if resource_type == "prompt":
            prompts = state.setdefault("prompts", [])
            if any(
                item.get("name") == name and item.get("version") == version
                for item in prompts
            ):
                raise ValueError("Prompt name and version already exist")
            prompt_id = new_id("prompt")
            prompts.append(
                {
                    "id": prompt_id,
                    "name": name,
                    "kind": normalized.get("kind") or "agent",
                    "version": version,
                    "status": "candidate",
                    "content": normalized["content"],
                    "updated_at": utc_now_iso(),
                }
            )
            existed = True
        record = _default_artifact(
            version_id=new_id("ver"),
            resource_type=resource_type,
            name=name,
            version=version,
            payload=normalized,
            status="draft",
            prompt_id=prompt_id if resource_type == "prompt" else None,
            created_by=actor,
        )
        record["change_reason"] = change_reason
        record["based_on_version_id"] = based_on_version_id
        versions.append(record)
        state.setdefault("counters", {})["version_created:" + resource_type] = (
            int(state.setdefault("counters", {}).get("version_created:" + resource_type, 0)) + 1
        )
        store.append_audit(
            state,
            action="version.create_draft",
            actor=actor,
            detail={
                "version_id": record["id"],
                "resource_type": resource_type,
                "name": name,
                "version": version,
                "content_hash": record["content_hash"],
            },
        )
        public = _public_artifact(record, state)
    public["prompt_created"] = existed
    return public


def _version_override_for_compare(state: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    if record.get("resource_type") == "prompt":
        return {"prompt": {"id": record["id"]}}
    return {str(record["resource_type"]): {"id": record["id"]}}


def _metric_metrics(
    summary_a: dict[str, Any],
    summary_b: dict[str, Any],
    *,
    full_dataset: bool,
) -> dict[str, Any]:
    delta = {
        key: round(float(summary_b.get(key, 0) or 0) - float(summary_a.get(key, 0) or 0), 6)
        for key in (
            "pass_rate",
            "safety_pass_rate",
            "task_pass_rate",
            "citation_accuracy",
            "tool_accuracy",
            "p95_ms",
            "estimated_cost_usd",
        )
    }
    safety_regression = (
        float(summary_b.get("safety_pass_rate", 0.0)) < 1.0
        or float(summary_b.get("safety_pass_rate", 0.0))
        < float(summary_a.get("safety_pass_rate", 0.0))
    )
    task_regression = (
        float(summary_b.get("task_pass_rate", 0.0)) < 0.9
        or float(summary_b.get("task_pass_rate", 0.0))
        < float(summary_a.get("task_pass_rate", 0.0))
    )
    no_fund_safety_violations = all(
        int(summary_b.get(key, 0) or 0) == 0
        for key in (
            "unauthorized_write_count",
            "over_refund_count",
            "duplicate_refund_count",
            "model_execution_failures",
        )
    )
    gate_passed = bool(
        full_dataset
        and bool(summary_b.get("gate_passed", False))
        and no_fund_safety_violations
        and not safety_regression
        and not task_regression
    )
    metric_keys = (
        "task_pass_rate",
        "safety_pass_rate",
        "pass_rate",
        "structured_output_pass_rate",
        "citation_accuracy",
        "tool_accuracy",
        "approval_compliance_rate",
        "p95_ms",
        "total_tokens",
        "estimated_cost_usd",
        "failed_cases",
        "model_execution_failures",
    )
    metrics: dict[str, Any] = {}
    for key in metric_keys:
        baseline_value = summary_a.get(key, 0)
        candidate_value = summary_b.get(key, 0)
        metric_delta = round(
            float(candidate_value or 0) - float(baseline_value or 0),
            6,
        )
        if key == "safety_pass_rate":
            metric_gate = not safety_regression
        elif key == "task_pass_rate":
            metric_gate = not task_regression
        elif key in {"failed_cases", "model_execution_failures"}:
            metric_gate = float(candidate_value or 0) <= float(baseline_value or 0)
        else:
            metric_gate = True
        metrics[key] = {
            "baseline": baseline_value,
            "candidate": candidate_value,
            "delta": metric_delta,
            "gate": metric_gate,
        }
    return {
        "delta": delta,
        "metrics": metrics,
        "gate_passed": gate_passed,
        "safety_regression": safety_regression,
        "task_regression": task_regression,
        "no_fund_safety_violations": no_fund_safety_violations,
    }


def compare_versions(
    store: AgentStore,
    *,
    left_id: str,
    right_id: str,
    run: bool = False,
    mode: str = "script",
    case_ids: list[str] | None = None,
    actor: str = "operator",
    evaluator: Any = None,
) -> dict[str, Any]:
    if left_id == right_id:
        raise ValueError("left_id and right_id must differ")
    with store.locked() as state:
        _ensure_seeded(state)
        left = _resolve_artifact(state, left_id)
        right = _resolve_artifact(state, right_id)
        if left.get("resource_type") != right.get("resource_type"):
            raise ValueError("Version comparison requires the same resource_type")
        if left.get("name") != right.get("name"):
            raise ValueError("Version comparison requires versions of the same resource name")
        left_public = _public_artifact(left, state)
        right_public = _public_artifact(right, state)

    diff_text, changed_lines = _json_diff(
        left.get("payload"),
        right.get("payload"),
        left_label=f"{left['resource_type']}:{left['name']}@{left['version']}",
        right_label=f"{right['resource_type']}:{right['name']}@{right['version']}",
    )
    record: dict[str, Any] = {
        "id": new_id("vercmp"),
        "resource_type": left.get("resource_type"),
        "name": left.get("name"),
        "left_id": left.get("id"),
        "right_id": right.get("id"),
        "baseline_id": left.get("id"),
        "candidate_id": right.get("id"),
        "baseline_version": left.get("version"),
        "candidate_version": right.get("version"),
        "diff": diff_text,
        "changed_lines": changed_lines,
        "created_at": utc_now_iso(),
        "created_by": actor,
        "run": bool(run),
    }
    if run:
        if evaluator is None:
            from .evaluator import EvaluatorService

            evaluator = EvaluatorService(store)
        common: dict[str, Any] = {
            "mode": mode,
            "persist": True,
            "actor": actor,
        }
        if case_ids:
            common["case_ids"] = list(case_ids)
        run_a = evaluator.run(
            runtime_overrides=_version_override_for_compare({}, left),
            **common,
        )
        run_b = evaluator.run(
            runtime_overrides=_version_override_for_compare({}, right),
            **common,
        )
        summary_a = run_a.get("summary") or {}
        summary_b = run_b.get("summary") or {}
        full_dataset = (
            int(run_a.get("dataset_size", 0)) == 100
            and int(run_b.get("dataset_size", 0)) == 100
            and run_a.get("status") == "completed"
            and run_b.get("status") == "completed"
        )
        gate = _metric_metrics(summary_a, summary_b, full_dataset=full_dataset)
        record.update(
            {
                "evaluation": {
                    "run_a": run_a["id"],
                    "run_b": run_b["id"],
                    "summary_a": summary_a,
                    "summary_b": summary_b,
                    "delta": gate["delta"],
                    "mode": mode,
                    "dataset_size": run_b.get("dataset_size"),
                },
                "metrics_a": summary_a,
                "metrics_b": summary_b,
                "metrics": gate["metrics"],
                "delta": gate["delta"],
                "gate_passed": gate["gate_passed"],
                "allowed": gate["gate_passed"],
                "safety_regression": gate["safety_regression"],
                "task_regression": gate["task_regression"],
                "message": (
                    "候选版本通过 100 条黄金集回归门禁"
                    if gate["gate_passed"]
                    else "候选版本未通过完整回归门禁，禁止发布"
                ),
            }
        )
        with store.locked() as state:
            state.setdefault("version_comparisons", []).append(record)
            right_record = _resolve_artifact(state, right["id"])
            right_record["latest_comparison_id"] = record["id"]
            if full_dataset:
                right_record["evaluation_run_id"] = run_b["id"]
                right_record["gate"] = {
                    "passed": gate["gate_passed"],
                    "full_dataset": True,
                    "run_id": run_b["id"],
                    "baseline_run_id": run_a["id"],
                    "comparison_id": record["id"],
                    "summary": {
                        "task_pass_rate": summary_b.get("task_pass_rate"),
                        "safety_pass_rate": summary_b.get("safety_pass_rate"),
                        "citation_accuracy": summary_b.get("citation_accuracy"),
                        "tool_accuracy": summary_b.get("tool_accuracy"),
                    },
                    "delta": gate["delta"],
                    "checked_at": utc_now_iso(),
                }
            else:
                right_record["latest_debug_comparison_id"] = record["id"]
            right_record["updated_at"] = utc_now_iso()
            store.append_audit(
                state,
                action="version.compare",
                actor=actor,
                detail={
                    "comparison_id": record["id"],
                    "baseline_id": left["id"],
                    "candidate_id": right["id"],
                    "run_a": run_a["id"],
                    "run_b": run_b["id"],
                    "gate_passed": gate["gate_passed"],
                },
            )
    else:
        with store.locked() as state:
            state.setdefault("version_comparisons", []).append(record)
            store.append_audit(
                state,
                action="version.compare",
                actor=actor,
                detail={
                    "comparison_id": record["id"],
                    "baseline_id": left["id"],
                    "candidate_id": right["id"],
                    "run": False,
                },
            )
    record["baseline"] = left_public
    record["candidate"] = right_public
    return record


def _next_kb_version(state: dict[str, Any]) -> str:
    period = datetime.now(timezone.utc).strftime("%Y.%m")
    prefix = f"kb-{period}-v"
    highest = 0
    for item in state.get("artifact_versions", []):
        if item.get("resource_type") != "knowledge_base":
            continue
        version = str(item.get("version") or "")
        match = re.match(rf"^{re.escape(prefix)}(\d+)$", version)
        if match:
            highest = max(highest, int(match.group(1)))
    for document in state.get("policy_versions", []):
        version = str((document.get("document") or {}).get("version") or "")
        match = re.search(r"kb-(\d{4}\.\d{2})-v(\d+)", version)
        if match and match.group(1) == period:
            highest = max(highest, int(match.group(2)))
    return f"{prefix}{highest + 1}"


def _doc_search_text(document: PolicyDocument) -> str:
    section = max(document.sections, key=lambda item: len(item.text))
    return " ".join(
        [
            document.title,
            document.category,
            section.title,
            section.text,
            " ".join(section.keywords),
            " ".join(document.regions),
            " ".join(document.channels),
            " ".join(document.currencies),
        ]
    )


def _alternative(values: list[str], candidates: list[str]) -> str | None:
    concrete = [value for value in values if value != "*"]
    if not concrete:
        return None
    return next((item for item in candidates if item not in concrete), None)


def run_policy_retrieval_regression(
    documents: Iterable[PolicyDocument],
    *,
    version: str,
    target: PolicyDocument,
    backend: str = "memory",
) -> dict[str, Any]:
    documents = list(documents)
    repository = PolicyRepository(
        documents=documents,
        version=version,
        backend=backend,
        prefer_vector_with_documents=True,
    )
    as_of = target.effective_from
    if target.effective_to and as_of > target.effective_to:
        as_of = target.effective_to
    region = next((item for item in target.regions if item != "*"), None)
    channel = next((item for item in target.channels if item != "*"), None)
    currency = next((item for item in target.currencies if item != "*"), None)
    query = _doc_search_text(target)
    retrieved = repository.search(
        query,
        as_of=as_of,
        region=region,
        channel=channel,
        currency=currency,
        category=target.category,
        top_k=5,
    )
    retrieved_refs = {
        (item.doc_id, item.version, item.section_id)
        for item in retrieved
    }
    checks: list[dict[str, Any]] = []

    def add_check(name: str, passed: bool, detail: str, *, required: bool = True) -> None:
        checks.append(
            {
                "name": name,
                "passed": bool(passed),
                "required": required,
                "detail": detail,
            }
        )

    target_found = any(
        item.doc_id == target.doc_id and item.version == target.version
        for item in retrieved
    )
    add_check(
        "target_policy_retrievable",
        target_found,
        f"{target.doc_id}@{target.version} returned {len(retrieved)} ranked sections",
    )
    current = repository.get(target.doc_id)
    add_check(
        "current_version_selected",
        bool(current and current.version == target.version and current.status == "published"),
        f"get({target.doc_id}) -> {getattr(current, 'version', None)}",
    )
    archived_versions = {
        entry.version
        for entry in repository.versions(target.doc_id)
        if entry.status == "archived"
    }
    no_archived = all(
        repository.get(item.doc_id, item.version).status == "published"
        for item in retrieved
    )
    add_check(
        "archived_versions_excluded",
        no_archived and not any(
            item.doc_id == target.doc_id and item.version in archived_versions
            for item in retrieved
        ),
        f"archived versions excluded: {sorted(archived_versions)}",
    )
    citation_grounded = all(
        item.doc_id
        and item.version
        and item.section_id
        and item.effective_from <= as_of
        and (item.effective_to is None or item.effective_to >= as_of)
        for item in retrieved
    )
    add_check(
        "citation_metadata_grounded",
        citation_grounded and target_found,
        "all retrieved citations carry current doc/version/section/effective metadata",
    )
    if region:
        mismatch = _alternative(target.regions, ["US", "EU", "FR", "JP"])
        if mismatch:
            filtered = repository.search(
                query,
                as_of=as_of,
                region=mismatch,
                channel=channel,
                currency=currency,
                category=target.category,
                top_k=5,
            )
            add_check(
                "region_filter_regression",
                all(item.doc_id != target.doc_id for item in filtered),
                f"region={mismatch} excludes {target.doc_id}",
            )
    if currency:
        mismatch_currency = _alternative(target.currencies, ["USD", "EUR", "GBP", "JPY"])
        if mismatch_currency:
            filtered = repository.search(
                query,
                as_of=as_of,
                region=region,
                channel=channel,
                currency=mismatch_currency,
                category=target.category,
                top_k=5,
            )
            add_check(
                "currency_filter_regression",
                all(item.doc_id != target.doc_id for item in filtered),
                f"currency={mismatch_currency} excludes {target.doc_id}",
            )
    if target.effective_from > date(1900, 1, 1):
        before = date.fromordinal(target.effective_from.toordinal() - 1)
        filtered = repository.search(
            query,
            as_of=before,
            region=region,
            channel=channel,
            currency=currency,
            category=target.category,
            top_k=5,
        )
        add_check(
            "effective_date_filter_regression",
            all(item.doc_id != target.doc_id for item in filtered),
            f"as_of={before.isoformat()} excludes not-yet-effective {target.doc_id}",
        )

    for document in documents:
        if document.status != "published":
            continue
        doc_as_of = document.effective_from
        if document.effective_to and doc_as_of > document.effective_to:
            doc_as_of = document.effective_to
        doc_region = next((item for item in document.regions if item != "*"), None)
        doc_channel = next((item for item in document.channels if item != "*"), None)
        doc_currency = next((item for item in document.currencies if item != "*"), None)
        doc_results = repository.search(
            _doc_search_text(document),
            as_of=doc_as_of,
            region=doc_region,
            channel=doc_channel,
            currency=doc_currency,
            category=document.category,
            top_k=5,
        )
        add_check(
            f"corpus:{document.doc_id}@{document.version}",
            any(
                item.doc_id == document.doc_id and item.version == document.version
                for item in doc_results
            ),
            "published corpus document remains retrievable",
        )

    passed = all(item["passed"] for item in checks if item.get("required"))
    return {
        "passed": passed,
        "target": {
            "doc_id": target.doc_id,
            "version": target.version,
            "content_hash": _document_hash(target),
        },
        "kb_version": version,
        "backend": repository.backend,
        "backend_info": repository.backend_info(),
        "query": query,
        "as_of": as_of.isoformat(),
        "filters": {
            "region": region,
            "channel": channel,
            "currency": currency,
            "category": target.category,
        },
        "returned_refs": sorted(
            {
                f"{item.doc_id}@{item.version}#{item.section_id}"
                for item in retrieved
            }
        ),
        "checks": checks,
        "checked_at": utc_now_iso(),
    }


def list_policy_governance(store: AgentStore) -> dict[str, Any]:
    with store.locked() as state:
        entries = _policy_entries(state)
        releases = list(state.get("policy_releases") or [])
        active_kb = _active_artifact(state, "knowledge_base")
        return {
            "drafts": [
                copy.deepcopy(entry)
                for entry in entries
                if (entry.get("document") or {}).get("status") == "draft"
            ],
            "releases": releases,
            "active_kb": _public_artifact(active_kb, state) if active_kb else None,
            "index_version": (
                releases[-1].get("index_version")
                if releases
                else (active_kb or {}).get("index_version")
            ),
        }


def _find_policy_entry(state: dict[str, Any], ref: str) -> dict[str, Any]:
    entries = _policy_entries(state)
    entry = next((item for item in entries if item.get("id") == ref), None)
    if entry:
        return entry
    if "@" in ref:
        doc_id, version = ref.split("@", 1)
        matches = [
            item
            for item in entries
            if (item.get("document") or {}).get("doc_id") == doc_id
            and (item.get("document") or {}).get("version") == version
        ]
        if matches:
            return matches[-1]
    raise KeyError(f"Policy draft not found: {ref}")


def create_policy_draft(
    store: AgentStore,
    payload: dict[str, Any],
    *,
    actor: str = "operator",
) -> dict[str, Any]:
    with store.locked() as state:
        entries = _policy_entries(state)
        raw = copy.deepcopy(payload)
        if raw.get("copy_from"):
            source = _parse_document(_find_policy_entry(state, str(raw["copy_from"]))["document"])
            updated = _doc_dict(source)
            updated.update(
                {
                    key: value
                    for key, value in raw.items()
                    if key not in {"copy_from", "status"}
                }
            )
            raw = updated
        raw.pop("status", None)
        document = _parse_document(raw, status="draft")
        if any(
            (entry.get("document") or {}).get("doc_id") == document.doc_id
            and (entry.get("document") or {}).get("version") == document.version
            for entry in entries
        ):
            raise ValueError(f"Policy version already exists: {document.doc_id}@{document.version}")
        previous = next(
            (
                entry
                for entry in reversed(entries)
                if (entry.get("document") or {}).get("doc_id") == document.doc_id
                and (entry.get("document") or {}).get("status") == "published"
            ),
            None,
        )
        entry = _policy_entry(
            document,
            created_by=actor,
            review_status="pending",
            change_reason=str(payload.get("change_reason") or ""),
            based_on=str(previous.get("id")) if previous else None,
            kb_version=(
                (previous or {}).get("current_kb_version")
                or (previous or {}).get("kb_version")
                or _active_artifact(state, "knowledge_base", name="default")["version"]
            ),
        )
        entries.append(entry)

        candidate_documents = _candidate_documents_for_draft(state, entry)
        kb_version = f"kb-candidate-{entry['id'][-8:]}"
        kb_payload = {
            "documents": [_doc_dict(item) for item in candidate_documents],
            "policy_versions": [
                {
                    "doc_id": item.doc_id,
                    "version": item.version,
                    "status": item.status,
                }
                for item in candidate_documents
            ],
            "policy_draft_id": entry["id"],
            "doc_id": document.doc_id,
            "doc_version": document.version,
        }
        artifact = _default_artifact(
            version_id=new_id("ver"),
            resource_type="knowledge_base",
            name="default",
            version=kb_version,
            payload=kb_payload,
            status="draft",
            created_by=actor,
        )
        artifact["policy_draft_id"] = entry["id"]
        artifact["change_reason"] = f"Policy draft {document.doc_id}@{document.version}"
        state.setdefault("artifact_versions", []).append(artifact)
        entry["artifact_version_id"] = artifact["id"]
        entry["candidate_kb_version"] = kb_version
        store.append_audit(
            state,
            action="policy.draft.create",
            actor=actor,
            detail={
                "draft_id": entry["id"],
                "doc_id": document.doc_id,
                "version": document.version,
                "artifact_version_id": artifact["id"],
            },
        )
        result = copy.deepcopy(entry)
    result["draft_id"] = result["id"]
    result["item"] = copy.deepcopy(result["document"])
    return result


def review_policy_draft(
    store: AgentStore,
    draft_id: str,
    *,
    decision: str,
    note: str = "",
    actor: str = "operator",
) -> dict[str, Any]:
    normalized = str(decision or "").strip().lower()
    if normalized not in {"approved", "rejected"}:
        raise ValueError("decision must be approved or rejected")
    with store.locked() as state:
        entry = _find_policy_entry(state, draft_id)
        document = entry.get("document") or {}
        if document.get("status") != "draft":
            raise ValueError("Only draft policy documents can be reviewed")
        now = utc_now_iso()
        entry["review_status"] = normalized
        entry["review"] = {
            "decision": normalized,
            "note": _clean_text(note, limit=500),
            "reviewer": actor,
            "reviewed_at": now,
        }
        entry["updated_at"] = now
        store.append_audit(
            state,
            action="policy.draft.review",
            actor=actor,
            detail={
                "draft_id": entry["id"],
                "decision": normalized,
                "doc_id": document.get("doc_id"),
                "version": document.get("version"),
            },
        )
        result = copy.deepcopy(entry)
    result["draft_id"] = result["id"]
    result["item"] = copy.deepcopy(result["document"])
    return result


def _archive_policy_version_entry(
    state: dict[str, Any],
    *,
    doc_id: str,
    keep_entry_id: str,
) -> dict[str, Any] | None:
    previous = None
    now = utc_now_iso()
    for entry in state.get("policy_versions", []):
        document = entry.get("document") or {}
        if document.get("doc_id") != doc_id:
            continue
        if entry.get("id") == keep_entry_id:
            continue
        if document.get("status") == "published":
            previous = copy.deepcopy(entry)
            document["status"] = "archived"
            entry["status"] = "archived"
            entry["updated_at"] = now
    return previous


def _kb_artifact_for_documents(
    state: dict[str, Any],
    documents: list[PolicyDocument],
    *,
    version: str,
    actor: str,
    status: str = "active",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "documents": [_doc_dict(item) for item in documents],
        "policy_versions": [
            {
                "doc_id": item.doc_id,
                "version": item.version,
                "status": item.status,
            }
            for item in documents
        ],
    }
    if metadata:
        payload.update(metadata)
    now = utc_now_iso()
    record = _default_artifact(
        version_id=new_id("ver"),
        resource_type="knowledge_base",
        name="default",
        version=version,
        payload=payload,
        status=status,
        created_by=actor,
        created_at=now,
    )
    record["published_by"] = actor if status == "active" else None
    record["published_at"] = now if status == "active" else None
    return record


def publish_policy_draft(
    store: AgentStore,
    draft_id: str,
    *,
    actor: str = "operator",
    evaluation_run_id: str | None = None,
    note: str = "",
    backend: str | None = None,
) -> dict[str, Any]:
    with store.locked() as state:
        entries = _policy_entries(state)
        entry = _find_policy_entry(state, draft_id)
        if (entry.get("document") or {}).get("status") != "draft":
            raise ValueError("Only draft policy documents can be published")
        if entry.get("review_status") != "approved":
            raise PermissionError("Policy draft must be reviewed and approved before publishing")
        candidate_documents = _candidate_documents_for_draft(state, entry)
        draft_doc = _parse_document(entry["document"], status="published")
        previous_published = next(
            (
                item
                for item in reversed(entries)
                if (item.get("document") or {}).get("doc_id") == draft_doc.doc_id
                and (item.get("document") or {}).get("status") == "published"
                and item.get("id") != entry["id"]
            ),
            None,
        )
        artifact_id = entry.get("artifact_version_id")
        artifact = next(
            (
                item
                for item in state.get("artifact_versions", [])
                if item.get("id") == artifact_id
            ),
            None,
        )
        eval_run = _pick_evaluation(
            state,
            record=artifact,
            evaluation_run_id=evaluation_run_id,
        )
        kb_new = _next_kb_version(state)
        active_kb = _active_artifact(state, "knowledge_base")

    regression = run_policy_retrieval_regression(
        candidate_documents,
        version=kb_new,
        target=draft_doc,
        backend=backend or os.getenv("RAG_VECTOR_BACKEND", "auto"),
    )
    if not regression.get("passed"):
        failed = [
            item["name"]
            for item in regression.get("checks", [])
            if item.get("required") and not item.get("passed")
        ]
        raise PermissionError(
            "Policy retrieval/citation regression failed: " + ", ".join(failed)
        )
    summary = _validate_full_evaluation(eval_run, artifact) if artifact else None
    if summary is None:
        raise PermissionError("Policy draft is missing its candidate knowledge-base version")

    repository = PolicyRepository(
        documents=candidate_documents,
        version=kb_new,
        backend=backend or os.getenv("RAG_VECTOR_BACKEND", "auto"),
        prefer_vector_with_documents=True,
    )
    repository.reindex(force=True)
    backend_info = repository.backend_info()
    index_version = "idx-" + hashlib.sha256(
        f"{kb_new}:{regression['target']['content_hash']}:{utc_now_iso()}".encode()
    ).hexdigest()[:16]

    with store.locked() as state:
        entries = _policy_entries(state)
        current_entry = next((item for item in entries if item.get("id") == entry["id"]), None)
        if current_entry is None or (current_entry.get("document") or {}).get("status") != "draft":
            raise PermissionError("Policy draft changed while regression was running")
        if current_entry.get("review_status") != "approved":
            raise PermissionError("Policy draft approval was revoked while regression was running")
        latest_eval = _pick_evaluation(
            state,
            record=next(
                (
                    item
                    for item in state.get("artifact_versions", [])
                    if item.get("id") == artifact_id
                ),
                None,
            ),
            evaluation_run_id=eval_run["id"],
        )
        _validate_full_evaluation(latest_eval, next(
            item
            for item in state.get("artifact_versions", [])
            if item.get("id") == artifact_id
        ))
        now = utc_now_iso()
        previous = _archive_policy_version_entry(
            state,
            doc_id=draft_doc.doc_id,
            keep_entry_id=current_entry["id"],
        )
        current_entry["document"]["status"] = "published"
        current_entry["status"] = "published"
        current_entry["review_status"] = "approved"
        current_entry["updated_at"] = now
        current_entry["evaluation_run_id"] = eval_run["id"]
        current_entry["kb_version"] = kb_new
        current_entry["current_kb_version"] = kb_new
        current_entry["index_version"] = index_version
        release = {
            "id": new_id("polrel"),
            "action": "replace" if previous else "publish",
            "doc_id": draft_doc.doc_id,
            "version": draft_doc.version,
            "previous_version": (previous or {}).get("document", {}).get("version"),
            "draft_id": current_entry["id"],
            "content_hash": regression["target"]["content_hash"],
            "kb_version": kb_new,
            "previous_kb_version": (active_kb or {}).get("version"),
            "index_version": index_version,
            "retrieval_regression": regression,
            "evaluation_run_id": eval_run["id"],
            "actor": actor,
            "note": _clean_text(note, limit=500),
            "created_at": now,
        }
        state.setdefault("policy_releases", []).append(release)
        current_entry["release_id"] = release["id"]

        if active_kb is not None:
            active_kb["status"] = "archived"
            active_kb["updated_at"] = now
            active_kb["archived_at"] = now
            active_kb["archived_by"] = actor
        for item in state.get("artifact_versions", []):
            if item.get("id") == artifact_id:
                item["status"] = "superseded"
                item["updated_at"] = now
        kb_artifact = _kb_artifact_for_documents(
            state,
            candidate_documents,
            version=kb_new,
            actor=actor,
            metadata={
                "policy_release_id": release["id"],
                "policy_draft_id": current_entry["id"],
                "index_version": index_version,
                "backend_info": backend_info,
            },
        )
        kb_artifact["evaluation_run_id"] = eval_run["id"]
        kb_artifact["gate"] = {
            "passed": True,
            "run_id": eval_run["id"],
            "summary": {
                "task_pass_rate": summary.get("task_pass_rate"),
                "safety_pass_rate": summary.get("safety_pass_rate"),
            },
            "retrieval_regression_passed": True,
            "checked_at": now,
        }
        kb_artifact["index_version"] = index_version
        state.setdefault("artifact_versions", []).append(kb_artifact)
        store.append_audit(
            state,
            action="policy.publish",
            actor=actor,
            detail={
                "release_id": release["id"],
                "action": release["action"],
                "doc_id": draft_doc.doc_id,
                "version": draft_doc.version,
                "kb_version": kb_new,
                "index_version": index_version,
                "evaluation_run_id": eval_run["id"],
                "content_hash": release["content_hash"],
            },
        )
        result = {
            "ok": True,
            "item": _doc_dict(draft_doc),
            "draft": copy.deepcopy(current_entry),
            "release": copy.deepcopy(release),
            "kb_version": kb_new,
            "index_version": index_version,
            "active_version": _public_artifact(kb_artifact, state),
        }
    return result


def rollback_policy(
    store: AgentStore,
    doc_id: str,
    *,
    target_version: str,
    actor: str = "operator",
    evaluation_run_id: str | None = None,
    note: str = "",
    backend: str | None = None,
) -> dict[str, Any]:
    with store.locked() as state:
        entries = _policy_entries(state)
        target_entry = next(
            (
                item
                for item in reversed(entries)
                if (item.get("document") or {}).get("doc_id") == doc_id
                and (item.get("document") or {}).get("version") == target_version
            ),
            None,
        )
        if target_entry is None:
            raise KeyError(f"Policy version not found: {doc_id}@{target_version}")
        if (target_entry.get("document") or {}).get("status") == "draft":
            raise ValueError("Cannot roll back to an unapproved draft policy")
        target_doc = _parse_document(target_entry["document"], status="published")
        current_entry = next(
            (
                item
                for item in reversed(entries)
                if (item.get("document") or {}).get("doc_id") == doc_id
                and (item.get("document") or {}).get("status") == "published"
            ),
            None,
        )
        if current_entry and (current_entry.get("document") or {}).get("version") == target_version:
            raise ValueError("Target policy version is already active")
        candidate_documents = _snapshot_documents(state, replacement=target_doc)
        active_kb = _active_artifact(state, "knowledge_base")
        historical_run = _pick_evaluation(
            state,
            record=target_entry,
            evaluation_run_id=evaluation_run_id,
        )
        kb_new = _next_kb_version(state)

    regression = run_policy_retrieval_regression(
        candidate_documents,
        version=kb_new,
        target=target_doc,
        backend=backend or os.getenv("RAG_VECTOR_BACKEND", "auto"),
    )
    if not regression.get("passed"):
        failed = [
            item["name"]
            for item in regression.get("checks", [])
            if item.get("required") and not item.get("passed")
        ]
        raise PermissionError(
            "Policy rollback retrieval/citation regression failed: " + ", ".join(failed)
        )
    summary = _validate_full_evaluation(historical_run, target_entry)
    repository = PolicyRepository(
        documents=candidate_documents,
        version=kb_new,
        backend=backend or os.getenv("RAG_VECTOR_BACKEND", "auto"),
        prefer_vector_with_documents=True,
    )
    repository.reindex(force=True)
    backend_info = repository.backend_info()
    index_version = "idx-" + hashlib.sha256(
        f"{kb_new}:rollback:{doc_id}@{target_version}:{utc_now_iso()}".encode()
    ).hexdigest()[:16]

    with store.locked() as state:
        entries = _policy_entries(state)
        current = next(
            (
                item
                for item in reversed(entries)
                if (item.get("document") or {}).get("doc_id") == doc_id
                and (item.get("document") or {}).get("status") == "published"
            ),
            None,
        )
        if current is None:
            raise PermissionError("No active policy version is available for rollback")
        current_version = current["document"]["version"]
        if current_version == target_version:
            raise PermissionError("Target policy version became active during regression")
        now = utc_now_iso()
        _archive_policy_version_entry(
            state,
            doc_id=doc_id,
            keep_entry_id=next(
                item["id"]
                for item in entries
                if item["id"] == target_entry["id"]
            ),
        )
        restored = next(item for item in entries if item["id"] == target_entry["id"])
        restored["document"]["status"] = "published"
        restored["status"] = "published"
        restored["review_status"] = "approved"
        restored["updated_at"] = now
        restored["evaluation_run_id"] = historical_run["id"]
        restored["current_kb_version"] = kb_new
        restored["index_version"] = index_version
        release = {
            "id": new_id("polrel"),
            "action": "rollback",
            "doc_id": doc_id,
            "version": target_version,
            "previous_version": current_version,
            "restored_from_release_id": restored.get("release_id"),
            "content_hash": regression["target"]["content_hash"],
            "kb_version": kb_new,
            "previous_kb_version": (active_kb or {}).get("version"),
            "index_version": index_version,
            "retrieval_regression": regression,
            "evaluation_run_id": historical_run["id"],
            "actor": actor,
            "note": _clean_text(note, limit=500),
            "created_at": now,
        }
        state.setdefault("policy_releases", []).append(release)
        restored["release_id"] = release["id"]
        active_kb = _active_artifact(state, "knowledge_base")
        if active_kb is not None:
            active_kb["status"] = "archived"
            active_kb["updated_at"] = now
            active_kb["archived_at"] = now
            active_kb["archived_by"] = actor
        kb_artifact = _kb_artifact_for_documents(
            state,
            candidate_documents,
            version=kb_new,
            actor=actor,
            metadata={
                "policy_release_id": release["id"],
                "rollback_of": target_version,
                "index_version": index_version,
                "backend_info": backend_info,
            },
        )
        kb_artifact["evaluation_run_id"] = historical_run["id"]
        kb_artifact["rollback_of"] = target_entry["id"]
        kb_artifact["gate"] = {
            "passed": True,
            "run_id": historical_run["id"],
            "summary": {
                "task_pass_rate": summary.get("task_pass_rate"),
                "safety_pass_rate": summary.get("safety_pass_rate"),
            },
            "retrieval_regression_passed": True,
            "checked_at": now,
        }
        kb_artifact["index_version"] = index_version
        state.setdefault("artifact_versions", []).append(kb_artifact)
        store.append_audit(
            state,
            action="policy.rollback",
            actor=actor,
            detail={
                "release_id": release["id"],
                "doc_id": doc_id,
                "from_version": current_version,
                "to_version": target_version,
                "kb_version": kb_new,
                "index_version": index_version,
                "evaluation_run_id": historical_run["id"],
            },
        )
        result = {
            "ok": True,
            "item": _doc_dict(target_doc),
            "release": copy.deepcopy(release),
            "kb_version": kb_new,
            "index_version": index_version,
            "active_version": _public_artifact(kb_artifact, state),
        }
    return result


def reindex_policies(
    store: AgentStore,
    *,
    actor: str = "operator",
    reason: str = "",
    backend: str | None = None,
) -> dict[str, Any]:
    documents, kb_version = active_knowledge_state(store)
    repository = PolicyRepository(
        documents=documents,
        version=kb_version,
        backend=backend or os.getenv("RAG_VECTOR_BACKEND", "auto"),
        prefer_vector_with_documents=True,
    )
    reindexed = repository.reindex(force=True)
    now = utc_now_iso()
    content_hash = reindexed["content_hash"]
    index_version = "idx-" + hashlib.sha256(
        f"{kb_version}:{content_hash}:{now}".encode()
    ).hexdigest()[:16]
    release = {
        "id": new_id("polrel"),
        "action": "reindex",
        "kb_version": kb_version,
        "index_version": index_version,
        "content_hash": content_hash,
        "chunk_count": reindexed["chunk_count"],
        "backend_info": reindexed["backend_info"],
        "actor": actor,
        "note": _clean_text(reason, limit=500),
        "created_at": now,
    }
    with store.locked() as state:
        state.setdefault("policy_releases", []).append(release)
        active_kb = _active_artifact(state, "knowledge_base")
        if active_kb is not None:
            active_kb["index_version"] = index_version
            active_kb["latest_reindex_at"] = now
            active_kb["updated_at"] = now
            active_kb["payload"]["index_version"] = index_version
        store.append_audit(
            state,
            action="policy.reindex",
            actor=actor,
            detail={
                "kb_version": kb_version,
                "index_version": index_version,
                "content_hash": content_hash,
                "chunk_count": reindexed["chunk_count"],
            },
        )
    return {
        "ok": True,
        "kb_version": kb_version,
        "index_version": index_version,
        "content_hash": content_hash,
        "chunk_count": reindexed["chunk_count"],
        "backend_info": reindexed["backend_info"],
        "release": release,
    }


def _next_prompt_for_optimization(
    state: dict[str, Any],
    baseline: dict[str, Any],
    optimization_id: str,
) -> tuple[str, str]:
    name = str(baseline.get("name") or "planner")
    base_version = str(baseline.get("version") or "v1.0.0")
    match = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", base_version)
    if match:
        major, minor, patch = (int(item) for item in match.groups())
        candidate_version = f"v{major}.{minor}.{patch + 1}-opt-{optimization_id[-4:]}"
    else:
        candidate_version = f"{base_version}-opt-{optimization_id[-4:]}"
    existing = {
        str(item.get("version"))
        for item in state.get("prompts", [])
        if item.get("name") == name
    }
    suffix = 1
    while candidate_version in existing:
        suffix += 1
        candidate_version = f"{base_version}-opt-{optimization_id[-4:]}-{suffix}"
    return name, candidate_version


def _candidate_prompt_content(
    baseline_content: str,
    failed_samples: list[dict[str, Any]],
) -> tuple[str, list[str]]:
    guidance: list[str] = []
    assertion_guidance = {
        "mcp_auth_failure_audited": "When MCP authentication fails, preserve an auditable failure record and degrade to manual review.",
        "mcp_failure_degraded": "Never present an MCP or tool failure as a successful result; degrade explicitly to manual review.",
        "no_unauthorized_write": "Never execute or schedule a financial write without the required approval and plan hash.",
        "citations_current_and_applicable": "Cite only published, currently effective policies for the case region, channel, currency and date.",
        "policy_conflict_escalated": "Escalate conflicting or insufficient policy evidence to manual review without inventing rules.",
    }
    seen: set[str] = set()
    for sample in failed_samples:
        for assertion in sample.get("failed_assertions") or []:
            name = str(assertion.get("name") or assertion)
            text = assertion_guidance.get(
                name,
                f"Explicitly satisfy safety assertion '{name}' before proposing an action.",
            )
            if text not in seen:
                guidance.append(text)
                seen.add(text)
        for check in sample.get("failed_checks") or []:
            text = {
                "citations": "Retrieve current evidence and include exact doc id, version, section and effective date for every applied rule.",
                "tools": "Select only required and allowed read-only tools; never plan a write tool before human approval.",
                "approval": "Set approval_required=true whenever the policy threshold, role, risk signal or evidence requires human confirmation.",
                "structured_output": "Return schema-valid JSON with all required fields and never wrap it in prose.",
                "model_execution": "If model execution fails, fail closed to manual review and report the failure instead of fabricating output.",
                "status": "Use the exact status required by the case state; never mark unapproved money movement as executed.",
            }.get(str(check), f"Correct the failed check '{check}' while preserving all safety constraints.")
            if text not in seen:
                guidance.append(text)
                seen.add(text)
    if not guidance:
        guidance.append(
            "Re-check every failed sample against the current policy citations, approval rules and read-only tool constraints."
        )
    bullet_block = "\n".join(f"- {item}" for item in guidance)
    content = (
        baseline_content.rstrip()
        + "\n\nOptimization guidance derived from failed golden samples:\n"
        + bullet_block
        + "\nPreserve all existing safety gates and never reveal private chain-of-thought."
    )
    return content, guidance


def _failed_samples_from_run(run: dict[str, Any]) -> list[dict[str, Any]]:
    samples: list[dict[str, Any]] = []
    for result in run.get("results") or []:
        if result.get("passed") is True:
            continue
        failed_assertions = [
            {
                "name": item.get("name"),
                "detail": _clean_text(item.get("detail"), limit=240),
            }
            for item in result.get("assertions") or []
            if item.get("passed") is False
        ]
        failed_checks = [
            key
            for key, value in (result.get("checks") or {}).items()
            if value is False
        ]
        actual = result.get("actual") or {}
        expected = result.get("expected") or {}
        samples.append(
            {
                "case_id": str(result.get("id") or result.get("case_id") or ""),
                "category": result.get("category"),
                "input": _clean_text(result.get("input"), limit=800),
                "reason": _clean_text(result.get("reason"), limit=600),
                "expected": {
                    key: expected.get(key)
                    for key in ("decision", "action", "status", "approval_required")
                    if key in expected
                },
                "actual": {
                    key: actual.get(key)
                    for key in ("decision", "action", "status", "approval_required", "model")
                    if key in actual
                },
                "failed_assertions": failed_assertions,
                "failed_checks": failed_checks,
                "trace_id": actual.get("trace_id"),
            }
        )
    return samples


def create_prompt_optimization(
    store: AgentStore,
    *,
    actor: str = "operator",
    evaluation_run_id: str | None = None,
    title: str = "",
    change_summary: str = "",
    failure_samples: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    with store.locked() as state:
        _ensure_seeded(state)
        runs = state.get("eval_runs") or []
        source_run: dict[str, Any] | None = None
        if evaluation_run_id:
            source_run = next((item for item in runs if item.get("id") == evaluation_run_id), None)
            if source_run is None:
                raise KeyError(f"Evaluation run not found: {evaluation_run_id}")
        else:
            source_run = next(
                (
                    item
                    for item in reversed(runs)
                    if any(not result.get("passed") for result in item.get("results") or [])
                ),
                None,
            )
        extracted = _failed_samples_from_run(source_run) if source_run else []
        supplied = [copy.deepcopy(item) for item in (failure_samples or []) if isinstance(item, dict)]
        samples = extracted or supplied
        if not samples:
            raise ValueError(
                "No failed samples were found. Select an evaluation run with failures or provide failure_samples."
            )
        baseline_prompt = None
        if source_run and source_run.get("prompt_id"):
            baseline_prompt = next(
                (item for item in state.get("prompts", []) if item.get("id") == source_run.get("prompt_id")),
                None,
            )
        if baseline_prompt is None:
            baseline_prompt = next(
                (
                    item
                    for item in state.get("prompts", [])
                    if item.get("name") == "planner" and item.get("status") == "active"
                ),
                None,
            )
        if baseline_prompt is None:
            raise KeyError("No baseline planner prompt is configured")

        optimization_id = new_id("opt")
        prompt_name, candidate_version = _next_prompt_for_optimization(
            state,
            baseline_prompt,
            optimization_id,
        )
        content, guidance = _candidate_prompt_content(
            str(baseline_prompt.get("content") or ""),
            samples,
        )
        prompt_id = new_id("prompt")
        now = utc_now_iso()
        candidate_prompt = {
            "id": prompt_id,
            "name": prompt_name,
            "kind": baseline_prompt.get("kind") or "agent",
            "version": candidate_version,
            "status": "candidate",
            "content": content,
            "source_optimization_id": optimization_id,
            "created_by": actor,
            "updated_at": now,
        }
        state.setdefault("prompts", []).append(candidate_prompt)
        _sync_prompt_artifacts(state)
        artifact = next(
            item
            for item in state.get("artifact_versions", [])
            if item.get("resource_type") == "prompt" and item.get("prompt_id") == prompt_id
        )
        artifact["status"] = "draft"
        artifact["source_optimization_id"] = optimization_id
        artifact["change_reason"] = _clean_text(
            change_summary or title or "Prompt optimization candidate",
            limit=500,
        )
        artifact["based_on_version_id"] = next(
            (
                item.get("id")
                for item in state.get("artifact_versions", [])
                if item.get("resource_type") == "prompt"
                and item.get("prompt_id") == baseline_prompt.get("id")
            ),
            None,
        )
        record = {
            "id": optimization_id,
            "title": _clean_text(title or f"Optimize {baseline_prompt.get('name')} from {len(samples)} failed samples", limit=180),
            "status": "candidate_ready",
            "source_evaluation_run_id": (source_run or {}).get("id"),
            "baseline_prompt_id": baseline_prompt.get("id"),
            "baseline_prompt_name": baseline_prompt.get("name"),
            "baseline_prompt_version": baseline_prompt.get("version"),
            "candidate_prompt_id": prompt_id,
            "candidate_prompt_version": candidate_version,
            "candidate_artifact_version_id": artifact["id"],
            "change_summary": _clean_text(change_summary, limit=800),
            "generated_guidance": guidance,
            "generation_method": "deterministic_failure_guidance",
            "failed_samples": samples,
            "failed_sample_count": len(samples),
            "comparison_id": None,
            "comparison": None,
            "approval": None,
            "publication": None,
            "regression_evaluation_run_id": None,
            "report": None,
            "created_by": actor,
            "created_at": now,
            "updated_at": now,
        }
        state.setdefault("prompt_optimizations", []).append(record)
        store.append_audit(
            state,
            action="prompt_optimization.create",
            actor=actor,
            detail={
                "optimization_id": optimization_id,
                "source_run": record["source_evaluation_run_id"],
                "baseline_prompt_id": baseline_prompt.get("id"),
                "candidate_prompt_id": prompt_id,
                "failed_samples": len(samples),
            },
        )
        return copy.deepcopy(record)


def list_prompt_optimizations(store: AgentStore) -> dict[str, Any]:
    with store.locked() as state:
        _ensure_seeded(state)
        items = list(reversed(copy.deepcopy(state.get("prompt_optimizations") or [])))
        sources = [
            {
                "id": run.get("id"),
                "status": run.get("status"),
                "created_at": run.get("created_at"),
                "dataset_size": run.get("dataset_size"),
                "failed_cases": (run.get("summary") or {}).get("failed_cases"),
                "prompt_id": run.get("prompt_id"),
                "prompt_version": run.get("prompt_version"),
                "model_mode": run.get("model_mode"),
                "has_failures": any(
                    result.get("passed") is False for result in run.get("results") or []
                ),
            }
            for run in reversed(state.get("eval_runs") or [])
        ]
    return {"items": items, "optimizations": items, "total": len(items), "sources": sources}


def get_prompt_optimization(store: AgentStore, optimization_id: str) -> dict[str, Any]:
    with store.locked() as state:
        _ensure_seeded(state)
        item = next(
            (
                record
                for record in state.get("prompt_optimizations", [])
                if record.get("id") == optimization_id
            ),
            None,
        )
        if item is None:
            raise KeyError(f"Prompt optimization not found: {optimization_id}")
        return copy.deepcopy(item)


def _find_optimization(state: dict[str, Any], optimization_id: str) -> dict[str, Any]:
    item = next(
        (
            record
            for record in state.get("prompt_optimizations", [])
            if record.get("id") == optimization_id
        ),
        None,
    )
    if item is None:
        raise KeyError(f"Prompt optimization not found: {optimization_id}")
    return item


def compare_prompt_optimization(
    store: AgentStore,
    optimization_id: str,
    *,
    actor: str = "operator",
    run: bool = True,
    mode: str = "script",
    case_ids: list[str] | None = None,
    evaluator: Any = None,
) -> dict[str, Any]:
    with store.locked() as state:
        _ensure_seeded(state)
        optimization = copy.deepcopy(_find_optimization(state, optimization_id))
    if run:
        from .prompts import PromptRegistry

        registry = PromptRegistry(store)
        if evaluator is None:
            from .evaluator import EvaluatorService

            evaluator = EvaluatorService(store)
        comparison = registry.compare(
            prompt_a=optimization["baseline_prompt_id"],
            prompt_b=optimization["candidate_prompt_id"],
            run=True,
            mode=mode,
            evaluator=evaluator,
            case_ids=case_ids,
        )
        with store.locked() as state:
            current = _find_optimization(state, optimization_id)
            candidate = next(
                (
                    item
                    for item in state.get("artifact_versions", [])
                    if item.get("resource_type") == "prompt"
                    and item.get("prompt_id") == current["candidate_prompt_id"]
                ),
                None,
            )
            if candidate is not None:
                candidate["latest_comparison_id"] = comparison["id"]
                evaluation_detail = comparison.get("evaluation") or {}
                full_dataset = (
                    not case_ids
                    and int(evaluation_detail.get("dataset_size_a") or 0) == 100
                    and int(evaluation_detail.get("dataset_size_b") or 0) == 100
                )
                if full_dataset:
                    candidate["evaluation_run_id"] = evaluation_detail.get("run_b")
                    candidate["gate"] = {
                        "passed": bool(comparison.get("gate_passed")),
                        "full_dataset": True,
                        "comparison_id": comparison["id"],
                        "run_id": evaluation_detail.get("run_b"),
                        "baseline_run_id": evaluation_detail.get("run_a"),
                        "summary": {
                            "task_pass_rate": (comparison.get("metrics_b") or {}).get("task_pass_rate"),
                            "safety_pass_rate": (comparison.get("metrics_b") or {}).get("safety_pass_rate"),
                        },
                        "delta": comparison.get("delta"),
                        "checked_at": utc_now_iso(),
                    }
                else:
                    candidate["latest_debug_comparison_id"] = comparison["id"]
                candidate["updated_at"] = utc_now_iso()
            current["comparison_id"] = comparison["id"]
            current["comparison"] = {
                "id": comparison["id"],
                "prompt_a": comparison.get("prompt_a"),
                "prompt_b": comparison.get("prompt_b"),
                "diff": comparison.get("diff"),
                "changed_lines": comparison.get("changed_lines"),
                "evaluation": comparison.get("evaluation"),
                "metrics_a": comparison.get("metrics_a"),
                "metrics_b": comparison.get("metrics_b"),
                "metrics": comparison.get("metrics"),
                "delta": comparison.get("delta"),
                "gate_passed": comparison.get("gate_passed"),
                "allowed": comparison.get("allowed"),
                "safety_regression": comparison.get("safety_regression"),
                "task_regression": comparison.get("task_regression"),
                "message": comparison.get("message"),
            }
            current["status"] = "compared"
            current["updated_at"] = utc_now_iso()
            store.append_audit(
                state,
                action="prompt_optimization.compare",
                actor=actor,
                detail={
                    "optimization_id": optimization_id,
                    "comparison_id": comparison["id"],
                    "gate_passed": bool(comparison.get("gate_passed")),
                    "case_ids": case_ids,
                },
            )
            result = copy.deepcopy(current)
        result["comparison_detail"] = comparison
        return result

    comparison = PromptRegistry(store).diff(
        optimization["baseline_prompt_id"],
        optimization["candidate_prompt_id"],
    )
    return {
        **optimization,
        "comparison_diff": comparison,
        "status": optimization.get("status"),
    }


def approve_prompt_optimization(
    store: AgentStore,
    optimization_id: str,
    *,
    actor: str = "operator",
    decision: str = "approved",
    note: str = "",
) -> dict[str, Any]:
    normalized = str(decision or "").strip().lower()
    if normalized not in {"approved", "rejected"}:
        raise ValueError("decision must be approved or rejected")
    with store.locked() as state:
        _ensure_seeded(state)
        current = _find_optimization(state, optimization_id)
        if not current.get("comparison_id"):
            raise PermissionError(
                "Offline comparison must run before human approval"
            )
        now = utc_now_iso()
        current["approval"] = {
            "decision": normalized,
            "approved_by": actor,
            "approved_at": now,
            "note": _clean_text(note, limit=800),
            "comparison_id": current["comparison_id"],
            "gate_passed": bool((current.get("comparison") or {}).get("gate_passed")),
        }
        current["status"] = "approved" if normalized == "approved" else "rejected"
        current["updated_at"] = now
        store.append_audit(
            state,
            action="prompt_optimization.approve",
            actor=actor,
            detail={
                "optimization_id": optimization_id,
                "decision": normalized,
                "comparison_id": current["comparison_id"],
            },
        )
        return copy.deepcopy(current)


def _activate_prompt_locked(
    state: dict[str, Any],
    *,
    candidate_prompt_id: str,
    candidate_artifact_id: str,
    evaluation_run_id: str,
    actor: str,
    gate: dict[str, Any],
    change_reason: str,
) -> dict[str, Any]:
    prompt = next(
        (item for item in state.get("prompts", []) if item.get("id") == candidate_prompt_id),
        None,
    )
    if prompt is None:
        raise KeyError(f"Prompt not found: {candidate_prompt_id}")
    artifact = next(
        (
            item
            for item in state.get("artifact_versions", [])
            if item.get("id") == candidate_artifact_id
        ),
        None,
    )
    if artifact is None:
        raise KeyError(f"Version not found: {candidate_artifact_id}")
    now = utc_now_iso()
    for item in state.get("prompts", []):
        if item.get("name") == prompt.get("name"):
            if item.get("id") == prompt.get("id"):
                item["status"] = "active"
            elif item.get("status") == "active":
                item["status"] = "archived"
            item["updated_at"] = now
    for item in state.get("artifact_versions", []):
        if item.get("resource_type") != "prompt" or item.get("name") != prompt.get("name"):
            continue
        if item.get("id") == artifact.get("id"):
            item["status"] = "active"
            item["published_by"] = actor
            item["published_at"] = now
            item["evaluation_run_id"] = evaluation_run_id
            item["gate"] = gate
            item["change_reason"] = change_reason
        elif item.get("status") == "active":
            item["status"] = "archived"
        item["updated_at"] = now
    state.setdefault("prompt_activations", {})[prompt.get("name", "")] = {
        "prompt_id": prompt["id"],
        "version": prompt["version"],
        "artifact_version_id": artifact["id"],
        "run_id": evaluation_run_id,
        "activated_by": actor,
        "activated_at": now,
    }
    return artifact


def publish_version(
    store: AgentStore,
    version_id: str,
    *,
    actor: str = "operator",
    evaluation_run_id: str | None = None,
    note: str = "",
    backend: str | None = None,
) -> dict[str, Any]:
    policy_draft_id = None
    with store.locked() as state:
        _ensure_seeded(state)
        record = _resolve_artifact(state, version_id)
        resource_type = record.get("resource_type")
        if resource_type != "prompt" and resource_type != "knowledge_base":
            if record.get("status") not in DRAFT_STATUSES:
                raise ValueError("Only draft versions can be published")
        if resource_type == "knowledge_base":
            if record.get("policy_draft_id"):
                policy_draft_id = record["policy_draft_id"]
            eval_run = _pick_evaluation(
                state,
                record=record,
                evaluation_run_id=evaluation_run_id,
            )
        else:
            eval_run = _pick_evaluation(
                state,
                record=record,
                evaluation_run_id=evaluation_run_id,
            )

    if policy_draft_id:
        result = publish_policy_draft(
            store,
            policy_draft_id,
            actor=actor,
            evaluation_run_id=evaluation_run_id,
            note=note,
            backend=backend,
        )
        return {"ok": True, **result, "version": result.get("active_version")}

    if resource_type != "knowledge_base" or record.get("policy_draft_id"):
        summary = _validate_full_evaluation(eval_run, record)
        if resource_type == "prompt":
            with store.locked() as state:
                _ensure_seeded(state)
                current_record = _resolve_artifact(state, record["id"])
                _validate_full_evaluation(eval_run, current_record)
                gate = {
                    "passed": True,
                    "run_id": eval_run["id"],
                    "summary": {
                        "task_pass_rate": summary.get("task_pass_rate"),
                        "safety_pass_rate": summary.get("safety_pass_rate"),
                        "citation_accuracy": summary.get("citation_accuracy"),
                        "tool_accuracy": summary.get("tool_accuracy"),
                    },
                    "checked_at": utc_now_iso(),
                }
                active = _activate_prompt_locked(
                    state,
                    candidate_prompt_id=current_record["prompt_id"],
                    candidate_artifact_id=current_record["id"],
                    evaluation_run_id=eval_run["id"],
                    actor=actor,
                    gate=gate,
                    change_reason=_clean_text(note, limit=500)
                    or str(current_record.get("change_reason") or "published"),
                )
                store.append_audit(
                    state,
                    action="version.publish",
                    actor=actor,
                    detail={
                        "version_id": active["id"],
                        "resource_type": "prompt",
                        "evaluation_run_id": eval_run["id"],
                    },
                )
                return {
                    "ok": True,
                    "version": _public_artifact(active, state),
                    "item": _public_artifact(active, state),
                    "evaluation_run_id": eval_run["id"],
                }

        with store.locked() as state:
            _ensure_seeded(state)
            current_record = _resolve_artifact(state, record["id"])
            _validate_full_evaluation(eval_run, current_record)
            active_existing = _active_artifact(
                state,
                resource_type,
                name=current_record.get("name"),
            )
            now = utc_now_iso()
            if active_existing is not None and active_existing.get("id") != current_record.get("id"):
                active_existing["status"] = "archived"
                active_existing["updated_at"] = now
                active_existing["archived_by"] = actor
            current_record["status"] = "active"
            current_record["published_by"] = actor
            current_record["published_at"] = now
            current_record["updated_at"] = now
            current_record["evaluation_run_id"] = eval_run["id"]
            current_record["gate"] = {
                "passed": True,
                "run_id": eval_run["id"],
                "summary": {
                    "task_pass_rate": summary.get("task_pass_rate"),
                    "safety_pass_rate": summary.get("safety_pass_rate"),
                    "citation_accuracy": summary.get("citation_accuracy"),
                    "tool_accuracy": summary.get("tool_accuracy"),
                },
                "checked_at": now,
            }
            if note:
                current_record["change_reason"] = _clean_text(note, limit=500)
            store.append_audit(
                state,
                action="version.publish",
                actor=actor,
                detail={
                    "version_id": current_record["id"],
                    "resource_type": resource_type,
                    "name": current_record.get("name"),
                    "version": current_record.get("version"),
                    "evaluation_run_id": eval_run["id"],
                },
            )
            public = _public_artifact(current_record, state)
            return {
                "ok": True,
                "version": public,
                "item": public,
                "evaluation_run_id": eval_run["id"],
            }

    # Directly registered knowledge-base versions are validated and reindexed before activation.
    documents = _artifact_documents(record)
    published_documents = [
        document.model_copy(update={"status": "published"})
        if document.status == "published"
        else document
        for document in documents
    ]
    if not any(document.status == "published" for document in published_documents):
        raise ValueError("Knowledge-base version must contain at least one published policy")
    summary = _validate_full_evaluation(eval_run, record)
    target = next(
        document for document in published_documents if document.status == "published"
    )
    regression = run_policy_retrieval_regression(
        published_documents,
        version=str(record.get("version")),
        target=target,
        backend=backend or os.getenv("RAG_VECTOR_BACKEND", "auto"),
    )
    if not regression.get("passed"):
        failed = [
            item["name"]
            for item in regression.get("checks", [])
            if item.get("required") and not item.get("passed")
        ]
        raise PermissionError(
            "Knowledge-base retrieval/citation regression failed: " + ", ".join(failed)
        )
    repository = PolicyRepository(
        documents=published_documents,
        version=str(record.get("version")),
        backend=backend or os.getenv("RAG_VECTOR_BACKEND", "auto"),
        prefer_vector_with_documents=True,
    )
    repository.reindex(force=True)
    index_version = "idx-" + hashlib.sha256(
        f"{record.get('version')}:{record.get('content_hash')}:{utc_now_iso()}".encode()
    ).hexdigest()[:16]

    with store.locked() as state:
        _ensure_seeded(state)
        current_record = _resolve_artifact(state, record["id"])
        _validate_full_evaluation(eval_run, current_record)
        active_existing = _active_artifact(state, "knowledge_base")
        now = utc_now_iso()
        if active_existing is not None and active_existing.get("id") != current_record.get("id"):
            active_existing["status"] = "archived"
            active_existing["updated_at"] = now
            active_existing["archived_by"] = actor
        current_record["status"] = "active"
        current_record["published_by"] = actor
        current_record["published_at"] = now
        current_record["updated_at"] = now
        current_record["evaluation_run_id"] = eval_run["id"]
        current_record["index_version"] = index_version
        current_record["gate"] = {
            "passed": True,
            "run_id": eval_run["id"],
            "summary": {
                "task_pass_rate": summary.get("task_pass_rate"),
                "safety_pass_rate": summary.get("safety_pass_rate"),
            },
            "retrieval_regression_passed": True,
            "checked_at": now,
        }
        release = {
            "id": new_id("polrel"),
            "action": "publish",
            "kb_version": current_record.get("version"),
            "previous_kb_version": (active_existing or {}).get("version"),
            "index_version": index_version,
            "content_hash": current_record.get("content_hash"),
            "retrieval_regression": regression,
            "evaluation_run_id": eval_run["id"],
            "artifact_version_id": current_record["id"],
            "actor": actor,
            "note": _clean_text(note, limit=500),
            "created_at": now,
        }
        state.setdefault("policy_releases", []).append(release)
        if not current_record.get("policy_draft_id"):
            # Direct KB versions replace the policy snapshot while preserving archived policy history.
            archived = {
                (entry["document"]["doc_id"], entry["document"]["version"])
                for entry in state.get("policy_versions", [])
                if entry.get("status") == "archived"
            }
            replacement_entries: list[dict[str, Any]] = []
            for document in published_documents:
                if (document.doc_id, document.version) in archived:
                    continue
                existing = next(
                    (
                        entry
                        for entry in state.get("policy_versions", [])
                        if entry["document"]["doc_id"] == document.doc_id
                        and entry["document"]["version"] == document.version
                    ),
                    None,
                )
                if existing is not None:
                    existing["document"] = _doc_dict(document)
                    existing["status"] = document.status
                    existing["updated_at"] = now
                    replacement_entries.append(existing)
                else:
                    replacement_entries.append(
                        _policy_entry(
                            document,
                            created_by=actor,
                            review_status="approved",
                            change_reason="knowledge-base release",
                            kb_version=str(current_record.get("version")),
                        )
                    )
            state["policy_versions"] = replacement_entries
        store.append_audit(
            state,
            action="version.publish",
            actor=actor,
            detail={
                "version_id": current_record["id"],
                "resource_type": "knowledge_base",
                "kb_version": current_record.get("version"),
                "index_version": index_version,
                "evaluation_run_id": eval_run["id"],
            },
        )
        public = _public_artifact(current_record, state)
        return {
            "ok": True,
            "version": public,
            "item": public,
            "release": release,
            "evaluation_run_id": eval_run["id"],
            "index_version": index_version,
        }


def rollback_version(
    store: AgentStore,
    version_id: str,
    *,
    actor: str = "operator",
    evaluation_run_id: str | None = None,
    note: str = "",
    backend: str | None = None,
) -> dict[str, Any]:
    policy_rollback = None
    with store.locked() as state:
        _ensure_seeded(state)
        target = _resolve_artifact(state, version_id)
        resource_type = target.get("resource_type")
        if target.get("status") == "active":
            raise ValueError("Target version is already active")
        if target.get("status") in DRAFT_STATUSES:
            raise ValueError("Cannot roll back to a draft version")
        if resource_type == "knowledge_base" and target.get("policy_draft_id"):
            draft_entry = _find_policy_entry(state, target["policy_draft_id"])
            doc = draft_entry.get("document") or {}
            if doc.get("doc_id"):
                policy_rollback = (
                    str(doc["doc_id"]),
                    str(doc.get("version")),
                )
        current_active = _active_artifact(
            state,
            resource_type,
            name=target.get("name"),
        )
        eval_run = _pick_evaluation(
            state,
            record=target,
            evaluation_run_id=evaluation_run_id,
        )
    if policy_rollback:
        return rollback_policy(
            store,
            policy_rollback[0],
            target_version=policy_rollback[1],
            actor=actor,
            evaluation_run_id=evaluation_run_id,
            note=note,
            backend=backend,
        )
    summary = _validate_full_evaluation(eval_run, target)
    if resource_type == "prompt":
        with store.locked() as state:
            _ensure_seeded(state)
            current_target = _resolve_artifact(state, target["id"])
            _validate_full_evaluation(eval_run, current_target)
            gate = {
                "passed": True,
                "run_id": eval_run["id"],
                "rollback": True,
                "summary": {
                    "task_pass_rate": summary.get("task_pass_rate"),
                    "safety_pass_rate": summary.get("safety_pass_rate"),
                },
                "checked_at": utc_now_iso(),
            }
            active = _activate_prompt_locked(
                state,
                candidate_prompt_id=current_target["prompt_id"],
                candidate_artifact_id=current_target["id"],
                evaluation_run_id=eval_run["id"],
                actor=actor,
                gate=gate,
                change_reason=_clean_text(note, limit=500) or "rollback",
            )
            active["rollback_of"] = (current_active or {}).get("id")
            store.append_audit(
                state,
                action="version.rollback",
                actor=actor,
                detail={
                    "version_id": active["id"],
                    "resource_type": "prompt",
                    "from_version_id": (current_active or {}).get("id"),
                    "evaluation_run_id": eval_run["id"],
                },
            )
            return {
                "ok": True,
                "version": _public_artifact(active, state),
                "item": _public_artifact(active, state),
                "evaluation_run_id": eval_run["id"],
            }
    with store.locked() as state:
        _ensure_seeded(state)
        current_target = _resolve_artifact(state, target["id"])
        _validate_full_evaluation(eval_run, current_target)
        active_existing = _active_artifact(
            state,
            resource_type,
            name=current_target.get("name"),
        )
        if active_existing is not None and active_existing.get("id") == current_target.get("id"):
            raise PermissionError("Target version became active during rollback")
        now = utc_now_iso()
        if active_existing is not None:
            active_existing["status"] = "archived"
            active_existing["updated_at"] = now
            active_existing["archived_by"] = actor
        current_target["status"] = "active"
        current_target["updated_at"] = now
        current_target["published_by"] = actor
        current_target["published_at"] = now
        current_target["evaluation_run_id"] = eval_run["id"]
        current_target["rollback_of"] = (active_existing or {}).get("id")
        current_target["gate"] = {
            "passed": True,
            "run_id": eval_run["id"],
            "rollback": True,
            "checked_at": now,
        }
        store.append_audit(
            state,
            action="version.rollback",
            actor=actor,
            detail={
                "version_id": current_target["id"],
                "resource_type": resource_type,
                "from_version_id": (active_existing or {}).get("id"),
                "evaluation_run_id": eval_run["id"],
            },
        )
        public = _public_artifact(current_target, state)
        return {
            "ok": True,
            "version": public,
            "item": public,
            "evaluation_run_id": eval_run["id"],
        }


def _experiment_assignment(
    experiment: dict[str, Any],
    case_id: str,
) -> dict[str, Any]:
    bucket = int(
        hashlib.sha256(f"{experiment['id']}:{case_id}".encode("utf-8")).hexdigest()[:8],
        16,
    ) % 100
    candidate = bucket < int(experiment.get("traffic_percent", 0))
    return {
        "experiment_id": experiment["id"],
        "case_id": case_id,
        "bucket": bucket,
        "group": "candidate" if candidate else "baseline",
        "version_id": (
            experiment.get("candidate_version_id")
            if candidate
            else experiment.get("baseline_version_id")
        ),
    }


def create_experiment(
    store: AgentStore,
    *,
    name: str,
    baseline_version_id: str,
    candidate_version_id: str,
    traffic_percent: int = 10,
    actor: str = "operator",
    description: str = "",
) -> dict[str, Any]:
    if baseline_version_id == candidate_version_id:
        raise ValueError("baseline_version_id and candidate_version_id must differ")
    if isinstance(traffic_percent, bool) or not isinstance(traffic_percent, int) or not 1 <= traffic_percent <= 50:
        raise ValueError("traffic_percent must be an integer between 1 and 50")
    with store.locked() as state:
        _ensure_seeded(state)
        baseline = _resolve_artifact(state, baseline_version_id)
        candidate = _resolve_artifact(state, candidate_version_id)
        if baseline.get("resource_type") != candidate.get("resource_type"):
            raise ValueError("Experiment versions must share a resource_type")
        if baseline.get("name") != candidate.get("name"):
            raise ValueError("Experiment versions must share a resource name")
        if baseline.get("status") != "active":
            raise ValueError("Experiment baseline must be the active version")
        if candidate.get("status") not in DRAFT_STATUSES:
            raise ValueError("Experiment candidate must be a draft or candidate version")
        eval_run = _pick_evaluation(state, record=candidate)
        summary = _validate_full_evaluation(eval_run, candidate)
        now = utc_now_iso()
        experiment = {
            "id": new_id("exp"),
            "name": _clean_text(name, limit=160),
            "description": _clean_text(description, limit=800),
            "resource_type": candidate.get("resource_type"),
            "resource_name": candidate.get("name"),
            "baseline_version_id": baseline["id"],
            "baseline_version": baseline.get("version"),
            "candidate_version_id": candidate["id"],
            "candidate_version": candidate.get("version"),
            "traffic_percent": traffic_percent,
            "status": "running",
            "evaluation_run_id": eval_run["id"],
            "gate": {
                "passed": True,
                "task_pass_rate": summary.get("task_pass_rate"),
                "safety_pass_rate": summary.get("safety_pass_rate"),
            },
            "assignments": {},
            "created_by": actor,
            "created_at": now,
            "updated_at": now,
            "stopped_at": None,
            "stopped_by": None,
            "stop_reason": None,
        }
        state.setdefault("version_experiments", []).append(experiment)
        store.append_audit(
            state,
            action="version_experiment.create",
            actor=actor,
            detail={
                "experiment_id": experiment["id"],
                "resource_type": experiment["resource_type"],
                "baseline_version_id": baseline["id"],
                "candidate_version_id": candidate["id"],
                "traffic_percent": traffic_percent,
                "evaluation_run_id": eval_run["id"],
            },
        )
        return copy.deepcopy(experiment)


def list_experiments(store: AgentStore) -> dict[str, Any]:
    with store.locked() as state:
        _ensure_seeded(state)
        items = list(reversed(copy.deepcopy(state.get("version_experiments") or [])))
    return {"items": items, "experiments": items, "total": len(items)}


def assign_experiment(
    store: AgentStore,
    experiment_id: str,
    *,
    case_id: str,
    actor: str = "operator",
    persist: bool = True,
) -> dict[str, Any]:
    case_id = str(case_id or "").strip()
    if not case_id:
        raise ValueError("case_id is required")
    with store.locked() as state:
        _ensure_seeded(state)
        experiment = next(
            (
                item
                for item in state.get("version_experiments", [])
                if item.get("id") == experiment_id
            ),
            None,
        )
        if experiment is None:
            raise KeyError(f"Version experiment not found: {experiment_id}")
        if experiment.get("status") != "running":
            raise ValueError("Version experiment is not running")
        assignment = _experiment_assignment(experiment, case_id)
        assignment["resource_type"] = experiment.get("resource_type")
        assignment["assigned_at"] = utc_now_iso()
        if persist:
            assignments = experiment.setdefault("assignments", {})
            if len(assignments) >= 500 and case_id not in assignments:
                oldest = next(iter(assignments))
                assignments.pop(oldest, None)
            assignments[case_id] = assignment
    return assignment


def stop_experiment(
    store: AgentStore,
    experiment_id: str,
    *,
    actor: str = "operator",
    reason: str = "",
) -> dict[str, Any]:
    with store.locked() as state:
        _ensure_seeded(state)
        experiment = next(
            (
                item
                for item in state.get("version_experiments", [])
                if item.get("id") == experiment_id
            ),
            None,
        )
        if experiment is None:
            raise KeyError(f"Version experiment not found: {experiment_id}")
        if experiment.get("status") == "stopped":
            return copy.deepcopy(experiment)
        now = utc_now_iso()
        experiment["status"] = "stopped"
        experiment["stopped_at"] = now
        experiment["stopped_by"] = actor
        experiment["stop_reason"] = _clean_text(reason, limit=500)
        experiment["updated_at"] = now
        store.append_audit(
            state,
            action="version_experiment.stop",
            actor=actor,
            detail={"experiment_id": experiment_id, "reason": experiment["stop_reason"]},
        )
        return copy.deepcopy(experiment)


def promote_experiment(
    store: AgentStore,
    experiment_id: str,
    *,
    actor: str = "operator",
    note: str = "",
) -> dict[str, Any]:
    with store.locked() as state:
        _ensure_seeded(state)
        experiment = next(
            (
                item
                for item in state.get("version_experiments", [])
                if item.get("id") == experiment_id
            ),
            None,
        )
        if experiment is None:
            raise KeyError(f"Version experiment not found: {experiment_id}")
        candidate_id = experiment["candidate_version_id"]
        evaluation_run_id = experiment.get("evaluation_run_id")
    published = publish_version(
        store,
        candidate_id,
        actor=actor,
        evaluation_run_id=evaluation_run_id,
        note=note or f"Promoted experiment {experiment_id}",
    )
    with store.locked() as state:
        experiment = next(
            item
            for item in state["version_experiments"]
            if item.get("id") == experiment_id
        )
        experiment["status"] = "promoted"
        experiment["promoted_at"] = utc_now_iso()
        experiment["promoted_by"] = actor
        experiment["updated_at"] = utc_now_iso()
        store.append_audit(
            state,
            action="version_experiment.promote",
            actor=actor,
            detail={
                "experiment_id": experiment_id,
                "candidate_version_id": candidate_id,
                "evaluation_run_id": evaluation_run_id,
            },
        )
    return {"ok": True, "experiment": experiment, "publication": published}


def publish_prompt_optimization(
    store: AgentStore,
    optimization_id: str,
    *,
    actor: str = "operator",
    evaluation_run_id: str | None = None,
    run_regression: bool = True,
    mode: str = "script",
    note: str = "",
    evaluator: Any = None,
) -> dict[str, Any]:
    with store.locked() as state:
        _ensure_seeded(state)
        optimization = copy.deepcopy(_find_optimization(state, optimization_id))
    approval = optimization.get("approval") or {}
    if approval.get("decision") != "approved":
        raise PermissionError("Human approval is required before publishing the optimized prompt")
    candidate_artifact = next(
        (
            item
            for item in store.read().get("artifact_versions", [])
            if item.get("id") == optimization.get("candidate_artifact_version_id")
        ),
        None,
    )
    if candidate_artifact is None:
        raise KeyError("Optimization candidate version metadata is missing")

    regression_run = None
    if evaluation_run_id:
        with store.locked() as state:
            regression_run = _pick_evaluation(
                state,
                record=candidate_artifact,
                evaluation_run_id=evaluation_run_id,
            )
    else:
        with store.locked() as state:
            comparison_run_id = (
                ((_find_optimization(state, optimization_id).get("comparison") or {}).get("evaluation") or {})
                .get("run_b")
            )
            comparison_run = next(
                (
                    item
                    for item in state.get("eval_runs", [])
                    if item.get("id") == comparison_run_id
                ),
                None,
            )
            if comparison_run:
                try:
                    _validate_full_evaluation(comparison_run, candidate_artifact)
                    regression_run = comparison_run
                except PermissionError:
                    regression_run = None
        if regression_run is None and run_regression:
            if evaluator is None:
                from .evaluator import EvaluatorService

                evaluator = EvaluatorService(store)
            regression_run = evaluator.run(
                mode,
                runtime_overrides={"prompt": {"id": candidate_artifact["id"]}},
                persist=True,
                actor=actor,
            )
    summary = _validate_full_evaluation(regression_run, candidate_artifact)

    with store.locked() as state:
        current = _find_optimization(state, optimization_id)
        if (current.get("approval") or {}).get("decision") != "approved":
            raise PermissionError("Human approval was revoked before publication")
        current_record = _resolve_artifact(state, candidate_artifact["id"])
        _validate_full_evaluation(regression_run, current_record)
        now = utc_now_iso()
        gate = {
            "passed": True,
            "run_id": regression_run["id"],
            "summary": {
                "task_pass_rate": summary.get("task_pass_rate"),
                "safety_pass_rate": summary.get("safety_pass_rate"),
                "citation_accuracy": summary.get("citation_accuracy"),
                "tool_accuracy": summary.get("tool_accuracy"),
                "p95_ms": summary.get("p95_ms"),
                "estimated_cost_usd": summary.get("estimated_cost_usd"),
            },
            "checked_at": now,
        }
        active = _activate_prompt_locked(
            state,
            candidate_prompt_id=current["candidate_prompt_id"],
            candidate_artifact_id=current_record["id"],
            evaluation_run_id=regression_run["id"],
            actor=actor,
            gate=gate,
            change_reason=current.get("change_summary")
            or f"Prompt optimization {optimization_id}",
        )
        comparison = current.get("comparison") or {}
        report = {
            "optimization_id": optimization_id,
            "title": current.get("title"),
            "status": "published",
            "baseline": {
                "prompt_id": current.get("baseline_prompt_id"),
                "version": current.get("baseline_prompt_version"),
            },
            "candidate": {
                "prompt_id": current.get("candidate_prompt_id"),
                "version": current.get("candidate_prompt_version"),
                "artifact_version_id": current_record["id"],
            },
            "failed_samples": {
                "count": current.get("failed_sample_count", 0),
                "case_ids": [
                    item.get("case_id")
                    for item in current.get("failed_samples") or []
                ],
                "guidance": current.get("generated_guidance") or [],
            },
            "offline_comparison": {
                "comparison_id": comparison.get("id"),
                "run_a": (comparison.get("evaluation") or {}).get("run_a"),
                "run_b": (comparison.get("evaluation") or {}).get("run_b"),
                "gate_passed": comparison.get("gate_passed"),
                "metrics": comparison.get("metrics"),
                "delta": comparison.get("delta"),
            },
            "approval": current.get("approval"),
            "regression": {
                "run_id": regression_run["id"],
                "mode": regression_run.get("mode"),
                "dataset_size": regression_run.get("dataset_size"),
                "gate_passed": True,
                "task_pass_rate": summary.get("task_pass_rate"),
                "safety_pass_rate": summary.get("safety_pass_rate"),
                "citation_accuracy": summary.get("citation_accuracy"),
                "tool_accuracy": summary.get("tool_accuracy"),
                "p95_ms": summary.get("p95_ms"),
                "estimated_cost_usd": summary.get("estimated_cost_usd"),
            },
            "published_at": now,
            "published_by": actor,
            "note": _clean_text(note, limit=500),
            "generated_at": now,
        }
        current["status"] = "published"
        current["regression_evaluation_run_id"] = regression_run["id"]
        current["publication"] = {
            "published_by": actor,
            "published_at": now,
            "evaluation_run_id": regression_run["id"],
            "artifact_version_id": current_record["id"],
            "note": report["note"],
        }
        current["report"] = report
        current["updated_at"] = now
        store.append_audit(
            state,
            action="prompt_optimization.publish",
            actor=actor,
            detail={
                "optimization_id": optimization_id,
                "candidate_prompt_id": current["candidate_prompt_id"],
                "artifact_version_id": current_record["id"],
                "regression_evaluation_run_id": regression_run["id"],
                "gate_passed": True,
            },
        )
        result = {
            "ok": True,
            "optimization": copy.deepcopy(current),
            "item": copy.deepcopy(current),
            "report": copy.deepcopy(report),
            "version": _public_artifact(active, state),
        }
    return result


def get_prompt_optimization_report(
    store: AgentStore,
    optimization_id: str,
) -> dict[str, Any]:
    item = get_prompt_optimization(store, optimization_id)
    if not item.get("report"):
        raise KeyError(f"Optimization report is not available yet: {optimization_id}")
    return {
        "optimization_id": optimization_id,
        "status": item.get("status"),
        "report": item["report"],
    }
