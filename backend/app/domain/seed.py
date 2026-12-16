from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import hash_password
from ..models import (
    Alert,
    CustomerMemory,
    FeatureFlag,
    ProviderHealth,
    ReconciliationRun,
    Release,
    User,
    utcnow,
)
from ..providers import provider_catalog
from .reconciliation import run_reconciliation
from .scenarios import (
    SCENARIO_DEFINITIONS,
    create_scenario_dataset,
    seed_base_reference_data,
)


DEMO_PASSWORD = "demo123"

DEMO_USERS = [
    {
        "id": "usr_operator",
        "email": "operator@payresolve.local",
        "display_name": "林薇 · 运营专员",
        "role": "operator",
    },
    {
        "id": "usr_risk",
        "email": "risk@payresolve.local",
        "display_name": "周衡 · 风控/财务复核人",
        "role": "risk",
    },
    {
        "id": "usr_release",
        "email": "release@payresolve.local",
        "display_name": "陈序 · 平台/发布管理员",
        "role": "release",
    },
    {
        "id": "usr_audit",
        "email": "audit@payresolve.local",
        "display_name": "沈宁 · 审计查看者",
        "role": "audit",
    },
]

DEMO_FLAGS = [
    {
        "key": "multi_agent_orchestration",
        "enabled": True,
        "description": "协调 Agent 与证据/风险专家协作",
        "rollout_percent": 100,
    },
    {
        "key": "hybrid_policy_retrieval",
        "enabled": True,
        "description": "向量、关键词和结构化过滤混合政策检索",
        "rollout_percent": 100,
    },
    {
        "key": "prompt_regression_gate",
        "enabled": True,
        "description": "Prompt/规则发布前强制回放黄金集",
        "rollout_percent": 100,
    },
    {
        "key": "canary_release_gate",
        "enabled": True,
        "description": "本地金丝雀放量与资金安全门禁",
        "rollout_percent": 100,
    },
    {
        "key": "external_payment_dispatch",
        "enabled": False,
        "description": "真实支付渠道派发保持关闭；Demo 仅使用本地模拟器",
        "rollout_percent": 0,
    },
]


def seed_users(db: Session) -> None:
    for item in DEMO_USERS:
        if db.get(User, item["id"]):
            continue
        db.add(
            User(
                id=item["id"],
                email=item["email"],
                display_name=item["display_name"],
                role=item["role"],
                password_hash=hash_password(DEMO_PASSWORD),
                active=True,
            )
        )


def seed_demo(db: Session, *, run_initial_reconciliation: bool = True) -> dict:
    seed_users(db)
    seed_base_reference_data(db)
    db.flush()

    datasets = {}
    for definition in SCENARIO_DEFINITIONS:
        key = definition["key"]
        datasets[key] = create_scenario_dataset(db, key, 1).as_dict()
    db.flush()

    if db.scalar(select(FeatureFlag).limit(1)) is None:
        db.add_all(
            [
                FeatureFlag(
                    key=item["key"],
                    enabled=item["enabled"],
                    description=item["description"],
                    rollout_percent=item["rollout_percent"],
                    target_json={"environment": "local"},
                )
                for item in DEMO_FLAGS
            ]
        )

    if db.scalar(select(Release).limit(1)) is None:
        catalog = provider_catalog()
        db.add(
            Release(
                id="rel_2026_12_14_v1",
                version="1.0.0",
                stage="production",
                traffic_percent=100,
                status="active",
                created_by="usr_release",
                promoted_at=utcnow(),
                metrics_json={
                    "error_rate": 0.0,
                    "p95_latency_ms": 0,
                    "tool_failure_rate": 0.0,
                    "task_success_rate": 1.0,
                    "fund_safety_violations": 0,
                    "sample_size": 0,
                    "feature_flags": [item["key"] for item in DEMO_FLAGS if item["enabled"]],
                    "providers_unverified": len([item for item in catalog if not item["verified"]]),
                    "source": "local_seed_baseline",
                },
            )
        )

    if db.scalar(select(Alert).where(Alert.type == "channel_unverified").limit(1)) is None:
        catalog = provider_catalog()
        unverified = [item["name"] for item in catalog if not item["verified"]]
        db.add(
            Alert(
                id="alt_channels_unverified",
                severity="info",
                type="channel_unverified",
                status="open",
                source="provider_registry",
                message=(
                    "五家海外支付平台当前无测试凭据，真实 Sandbox 状态均为未验证；"
                    "本地流程仅通过 Local Simulator 验收。"
                ),
                evidence_json={
                    "providers": unverified,
                    "verification": "unverified",
                    "local_simulator": "verified",
                },
            )
        )
    if db.scalar(select(ProviderHealth).limit(1)) is None:
        db.add_all(
            [
                ProviderHealth(
                    provider_id=item["id"],
                    status="healthy" if item["verified"] else "unverified",
                    error_rate=0.0,
                    latency_ms=18 if item["verified"] else 0,
                    reason=(
                        "local deterministic simulator"
                        if item["verified"]
                        else "no test credentials; real sandbox unverified"
                    ),
                )
                for item in catalog
            ]
        )
    if db.scalar(select(CustomerMemory).limit(1)) is None:
        db.add(
            CustomerMemory(
                id="mem_daniel_language",
                customer_id="cus_daniel",
                key="language",
                value="English",
                confirmed=True,
                metadata_json={
                    "source": "synthetic_explicit_confirmation",
                    "scope": "customer",
                },
            )
        )
    db.flush()

    if run_initial_reconciliation:
        if db.scalar(select(ReconciliationRun).limit(1)) is None:
            run_reconciliation(db, trigger="seed")
    db.commit()
    return {
        "ok": True,
        "users": len(DEMO_USERS),
        "scenarios": list(datasets.keys()),
        "datasets": datasets,
    }


def reset_agent_store_safely() -> bool:
    try:
        from ..agent.store import AgentStore

        AgentStore().reset()
        return True
    except Exception:
        return False
