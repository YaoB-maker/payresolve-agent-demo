from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import FeatureFlag, Release, utcnow
from ..services.audit import utc_iso


TARGET_ALLOWLIST_KEYS = {
    "user_ids": ("user_ids", "users", "allowed_user_ids", "allowed_users", "user_id", "user"),
    "case_ids": ("case_ids", "cases", "allowed_case_ids", "allowed_cases", "case_id", "case"),
    "customer_ids": (
        "customer_ids",
        "customers",
        "allowed_customer_ids",
        "allowed_customers",
        "customer_id",
        "customer",
    ),
}
TARGET_EXCLUSION_KEYS = {
    "user_ids": ("exclude_user_ids", "denied_user_ids", "blocked_user_ids"),
    "case_ids": ("exclude_case_ids", "denied_case_ids", "blocked_case_ids"),
    "customer_ids": ("exclude_customer_ids", "denied_customer_ids", "blocked_customer_ids"),
}
KNOWN_TARGET_LIST_KEYS = {
    key
    for aliases in (*TARGET_ALLOWLIST_KEYS.values(), *TARGET_EXCLUSION_KEYS.values())
    for key in aliases
}


def stable_bucket(key: str, subject: str) -> int:
    digest = hashlib.sha256(f"{key}:{subject}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % 10000


def _as_values(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (str, int)):
        text = str(value).strip()
        return [text] if text else []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _matching_target_value(
    target: dict[str, Any],
    aliases_by_subject: dict[str, tuple[str, ...]],
    subjects: dict[str, str | None],
) -> tuple[str | None, str | None]:
    for subject_type, aliases in aliases_by_subject.items():
        value = subjects.get(subject_type)
        if not value:
            continue
        for alias in aliases:
            if value in _as_values(target.get(alias)):
                return subject_type, value
    return None, None


def evaluate_feature_flag(
    db: Session,
    key: str,
    *,
    user_id: str | None = None,
    case_id: str | None = None,
    customer_id: str | None = None,
) -> dict[str, Any]:
    flag = db.get(FeatureFlag, key)
    subjects = {
        "user_ids": str(user_id).strip() if user_id else None,
        "case_ids": str(case_id).strip() if case_id else None,
        "customer_ids": str(customer_id).strip() if customer_id else None,
    }
    bucket_subject = (
        subjects["customer_ids"]
        or subjects["user_ids"]
        or subjects["case_ids"]
        or "anonymous"
    )
    bucket = stable_bucket(key, bucket_subject)
    if not flag:
        return {
            "key": key,
            "enabled": False,
            "reason": "flag_not_found",
            "rollout_percent": 0,
            "bucket": bucket,
            "bucket_subject": bucket_subject,
            "target_matched": False,
            "subjects": subjects,
        }

    target = dict(flag.target_json or {})
    rollout_percent = max(0, min(100, int(flag.rollout_percent or 0)))
    target_matched = False
    matched_subject = None
    reason = "disabled"
    enabled = False

    if flag.enabled:
        excluded_type, excluded_value = _matching_target_value(
            target,
            TARGET_EXCLUSION_KEYS,
            subjects,
        )
        if excluded_value:
            subject_type = excluded_type.removesuffix("_ids")
            reason = f"{subject_type}_excluded"
            matched_subject = {subject_type: excluded_value}
        else:
            matched_type, matched_value = _matching_target_value(
                target,
                TARGET_ALLOWLIST_KEYS,
                subjects,
            )
            if matched_value:
                enabled = True
                target_matched = True
                reason = "target_allowlist"
                matched_subject = {matched_type[:-1]: matched_value}
            elif rollout_percent >= 100:
                enabled = True
                reason = "rollout_100_percent"
            elif rollout_percent > 0 and bucket < rollout_percent * 100:
                enabled = True
                reason = "rollout_bucket"
            elif rollout_percent <= 0:
                reason = "rollout_0_percent"
            else:
                reason = "outside_rollout_bucket"

    return {
        "key": key,
        "enabled": enabled,
        "reason": reason,
        "rollout_percent": rollout_percent,
        "bucket": bucket,
        "bucket_subject": bucket_subject,
        "target_matched": target_matched,
        "matched_subject": matched_subject,
        "target": target,
        "subjects": subjects,
        "evaluated_at": utc_iso(),
    }


def _latest_release(db: Session, status: str) -> Release | None:
    return db.scalar(
        select(Release)
        .where(Release.status == status)
        .order_by(Release.created_at.desc())
        .limit(1)
    )


def assign_release_context(
    db: Session,
    *,
    case_id: str | None = None,
    user_id: str | None = None,
    customer_id: str | None = None,
) -> dict[str, Any]:
    active = _latest_release(db, "active")
    canary = _latest_release(db, "canary")
    subject = str(customer_id or user_id or case_id or "anonymous").strip()
    bucket = stable_bucket("release", subject)
    selected: Release | None = None
    cohort = "baseline"
    reason = "no_release_configured"

    if canary is not None and canary.traffic_percent > 0:
        if bucket < canary.traffic_percent * 100:
            selected = canary
            cohort = "canary"
            reason = "canary_bucket"
    if selected is None and active is not None:
        selected = active
        cohort = "active"
        reason = "active_release"
    elif selected is None and canary is not None:
        selected = canary
        cohort = "canary"
        reason = "only_canary_available"

    return {
        "release_id": selected.id if selected else None,
        "release_version": selected.version if selected else "baseline",
        "release_cohort": cohort,
        "release_bucket": bucket,
        "release_subject": subject,
        "release_assignment_reason": reason,
        "release_assigned_at": utc_iso(utcnow()),
        "release_traffic_percent": selected.traffic_percent if selected else 0,
    }


def normalize_feature_flag_target(target: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(target, dict):
        raise ValueError("Feature Flag target 必须是对象")
    normalized = dict(target)
    for key, value in list(normalized.items()):
        if key in KNOWN_TARGET_LIST_KEYS:
            if not isinstance(value, (list, tuple, set, str)):
                raise ValueError(f"Feature Flag target.{key} 必须是数组或字符串")
            values = list(dict.fromkeys(_as_values(value)))
            if len(values) > 500:
                raise ValueError(f"Feature Flag target.{key} 最多允许 500 项")
            normalized[key] = values
        elif isinstance(value, (list, tuple)):
            normalized[key] = list(value)
    return normalized
