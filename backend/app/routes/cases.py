from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import select

from ..domain.cases import (
    add_case_memory,
    add_case_message,
    approve_case,
    cancel_case,
    case_detail,
    delete_case_memory,
    execute_case,
    handoff_case,
    inject_fault,
    list_cases_payload,
    reject_case,
    reset_case_memories,
    resume_case,
    return_case_for_information,
    run_case,
    scenario_cards,
    start_scenario,
)
from ..domain.state import require_case
from ..models import CustomerMemory
from ..schemas import (
    CaseCancelRequest,
    CaseMessageRequest,
    CaseRunRequest,
    FaultRequest,
    HandoffRequest,
    MemoryRequest,
    ReasonRequest,
    RequiredReasonRequest,
    ResumeRequest,
    ScenarioStartRequest,
)
from ..services.audit import lock_for
from .deps import AuthUser, CaseActor, DbSession, ReleaseActor, ScenarioActor


router = APIRouter(prefix="/api", tags=["cases"])


def _memory_dict(memory: CustomerMemory) -> dict:
    return {
        "id": memory.id,
        "customer_id": memory.customer_id,
        "key": memory.key,
        "value": memory.value,
        "confirmed": memory.confirmed,
        "metadata": memory.metadata_json or {},
        "created_at": memory.created_at.isoformat(timespec="milliseconds") + "Z",
        "updated_at": memory.updated_at.isoformat(timespec="milliseconds") + "Z",
    }


@router.get("/scenarios")
def get_scenarios(_user: AuthUser, db: DbSession) -> dict:
    return scenario_cards(db)


@router.post("/scenarios/{scenario_key}/start")
def post_start_scenario(
    scenario_key: str,
    user: ScenarioActor,
    db: DbSession,
    payload: ScenarioStartRequest | None = None,
) -> dict:
    reset = bool(payload.reset) if payload else False
    with lock_for(f"scenario:{scenario_key}"):
        case = start_scenario(
            db,
            scenario_key=scenario_key,
            reset=reset,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return case_detail(db, case)


@router.post("/scenarios/{scenario_key}/reset")
def post_reset_scenario(
    scenario_key: str,
    user: ScenarioActor,
    db: DbSession,
) -> dict:
    with lock_for(f"scenario:{scenario_key}"):
        case = start_scenario(
            db,
            scenario_key=scenario_key,
            reset=True,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        detail = case_detail(db, case)
        return {
            "ok": True,
            "scenario_key": scenario_key,
            "case_id": detail["id"],
            "case": detail,
        }


@router.get("/cases")
def get_cases(_user: AuthUser, db: DbSession) -> dict:
    return list_cases_payload(db)


@router.get("/cases/{case_id}")
def get_case(case_id: str, _user: AuthUser, db: DbSession) -> dict:
    case = require_case(db, case_id)
    return case_detail(db, case)


@router.post("/cases/{case_id}/messages")
def post_case_message(
    case_id: str,
    payload: CaseMessageRequest,
    user: CaseActor,
    db: DbSession,
) -> dict:
    with lock_for(f"case:{case_id}"):
        case = add_case_message(
            db,
            case_id=case_id,
            content=payload.content,
            actor_id=user.id,
            actor_role=user.role,
            role=payload.role,
        )
        db.commit()
        return case_detail(db, case)


@router.post("/cases/{case_id}/run")
def post_case_run(
    case_id: str,
    user: CaseActor,
    db: DbSession,
    payload: CaseRunRequest | None = None,
) -> dict:
    with lock_for(f"case:{case_id}"):
        case = run_case(
            db,
            case_id=case_id,
            actor_id=user.id,
            actor_role=user.role,
            max_duration_ms=payload.max_duration_ms if payload else None,
        )
        db.commit()
        return case_detail(db, case)


@router.post("/cases/{case_id}/cancel")
def post_case_cancel(
    case_id: str,
    user: CaseActor,
    db: DbSession,
    payload: CaseCancelRequest | None = None,
) -> dict:
    with lock_for(f"case:{case_id}"):
        case = cancel_case(
            db,
            case_id=case_id,
            actor_id=user.id,
            actor_role=user.role,
            reason=(payload.reason if payload else "") or "operator_cancelled",
        )
        db.commit()
        return case_detail(db, case)


@router.post("/cases/{case_id}/approve")
def post_case_approve(
    case_id: str,
    user: CaseActor,
    db: DbSession,
    payload: ReasonRequest | None = None,
) -> dict:
    with lock_for(f"case:{case_id}"):
        case = approve_case(
            db,
            case_id=case_id,
            reason=(payload.reason or "批准当前方案") if payload else "批准当前方案",
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return case_detail(db, case)


@router.post("/cases/{case_id}/return")
def post_case_return(
    case_id: str,
    payload: RequiredReasonRequest,
    user: CaseActor,
    db: DbSession,
) -> dict:
    with lock_for(f"case:{case_id}"):
        case = return_case_for_information(
            db,
            case_id=case_id,
            reason=payload.reason,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return case_detail(db, case)


@router.post("/cases/{case_id}/reject")
def post_case_reject(
    case_id: str,
    payload: RequiredReasonRequest,
    user: CaseActor,
    db: DbSession,
) -> dict:
    with lock_for(f"case:{case_id}"):
        case = reject_case(
            db,
            case_id=case_id,
            reason=payload.reason,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return case_detail(db, case)


@router.post("/cases/{case_id}/faults")
def post_case_fault(
    case_id: str,
    user: ReleaseActor,
    db: DbSession,
    payload: FaultRequest | None = None,
) -> dict:
    with lock_for(f"case:{case_id}"):
        case = inject_fault(
            db,
            case_id=case_id,
            fault_type=payload.fault_type if payload else None,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return case_detail(db, case)


@router.post("/cases/{case_id}/execute")
def post_case_execute(case_id: str, user: CaseActor, db: DbSession) -> dict:
    with lock_for(f"case:{case_id}"):
        case = execute_case(
            db,
            case_id=case_id,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return case_detail(db, case)


@router.post("/cases/{case_id}/resume")
def post_case_resume(
    case_id: str,
    user: CaseActor,
    db: DbSession,
    payload: ResumeRequest | None = None,
) -> dict:
    reason = (payload.reason if payload else None) or "operator_requested_resume"
    with lock_for(f"case:{case_id}"):
        case = resume_case(
            db,
            case_id=case_id,
            reason=reason,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return case_detail(db, case)


@router.post("/cases/{case_id}/handoff")
def post_case_handoff(
    case_id: str,
    payload: HandoffRequest,
    user: CaseActor,
    db: DbSession,
) -> dict:
    with lock_for(f"case:{case_id}"):
        case = handoff_case(
            db,
            case_id=case_id,
            to_role=payload.to_role,
            note=payload.note,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return case_detail(db, case)


@router.get("/cases/{case_id}/memories")
def get_case_memories(case_id: str, _user: AuthUser, db: DbSession) -> dict:
    case = require_case(db, case_id)
    memories = list(
        db.scalars(
            select(CustomerMemory)
            .where(CustomerMemory.customer_id == case.customer_id)
            .order_by(CustomerMemory.created_at.asc())
        )
    )
    items = [_memory_dict(memory) for memory in memories]
    return {
        "items": items,
        "memories": items,
        "customer_id": case.customer_id,
        "case_id": case.id,
        "scope": "customer_only",
    }


@router.post("/cases/{case_id}/memories")
def post_case_memory(
    case_id: str,
    payload: MemoryRequest,
    user: CaseActor,
    db: DbSession,
) -> dict:
    with lock_for(f"case:{case_id}"):
        add_case_memory(
            db,
            case_id=case_id,
            key=payload.key,
            value=payload.value,
            confirmed=payload.confirmed,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        case = require_case(db, case_id)
        return case_detail(db, case)


@router.delete("/cases/{case_id}/memories/{memory_id}")
def delete_memory(
    case_id: str,
    memory_id: str,
    user: CaseActor,
    db: DbSession,
) -> dict:
    with lock_for(f"case:{case_id}"):
        case = delete_case_memory(
            db,
            case_id=case_id,
            memory_id=memory_id,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return case_detail(db, case)


@router.post("/cases/{case_id}/memories/reset")
def post_reset_memories(case_id: str, user: CaseActor, db: DbSession) -> dict:
    with lock_for(f"case:{case_id}"):
        case = reset_case_memories(
            db,
            case_id=case_id,
            actor_id=user.id,
            actor_role=user.role,
        )
        db.commit()
        return case_detail(db, case)
