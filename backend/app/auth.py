from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from collections.abc import Callable

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import AuditEvent, User


PBKDF2_ITERATIONS = 120_000
ROLE_ALIASES = {
    "risk_finance": "risk",
    "finance": "risk",
    "admin": "release",
    "release_admin": "release",
    "auditor": "audit",
}
ROLE_LABELS = {
    "operator": "运营专员",
    "risk": "风控/财务复核人",
    "release": "平台/发布管理员",
    "audit": "审计查看者",
}


def canonical_role(role: str) -> str:
    normalized = (role or "").strip().lower()
    return ROLE_ALIASES.get(normalized, normalized)


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    if not password:
        raise ValueError("Password cannot be empty")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return "pbkdf2_sha256${}${}${}".format(
        PBKDF2_ITERATIONS,
        base64.urlsafe_b64encode(salt).decode("ascii"),
        base64.urlsafe_b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations_raw, salt_raw, digest_raw = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        iterations = int(iterations_raw)
        salt = base64.urlsafe_b64decode(salt_raw.encode("ascii"))
        expected = base64.urlsafe_b64decode(digest_raw.encode("ascii"))
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, iterations
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode((value + padding).encode("ascii"))


def create_session_token(user: User, *, now: int | None = None) -> str:
    settings = get_settings()
    issued_at = int(now if now is not None else time.time())
    payload = {
        "uid": user.id,
        "role": canonical_role(user.role),
        "iat": issued_at,
        "exp": issued_at + settings.session_max_age_seconds,
        "nonce": secrets.token_hex(8),
    }
    encoded_payload = _b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signature = hmac.new(
        settings.session_secret.encode("utf-8"),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded_payload}.{_b64encode(signature)}"


def decode_session_token(token: str, *, now: int | None = None) -> dict | None:
    settings = get_settings()
    try:
        encoded_payload, encoded_signature = token.split(".", 1)
        expected = hmac.new(
            settings.session_secret.encode("utf-8"),
            encoded_payload.encode("ascii"),
            hashlib.sha256,
        ).digest()
        actual = _b64decode(encoded_signature)
        if not hmac.compare_digest(actual, expected):
            return None
        payload = json.loads(_b64decode(encoded_payload).decode("utf-8"))
        current = int(now if now is not None else time.time())
        if int(payload.get("exp", 0)) <= current:
            return None
        if int(payload.get("iat", current + 1)) > current + 60:
            return None
        return payload
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def _extract_token(request: Request) -> str | None:
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    settings = get_settings()
    return request.cookies.get(settings.cookie_name)


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    token = _extract_token(request)
    payload = decode_session_token(token) if token else None
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录或会话已过期",
        )
    user = db.get(User, str(payload.get("uid", "")))
    if not user or not user.active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="账号不存在或已停用",
        )
    if canonical_role(user.role) != canonical_role(str(payload.get("role", ""))):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="会话角色已变更，请重新登录",
        )
    request.state.user = user
    return user


def get_optional_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User | None:
    token = _extract_token(request)
    payload = decode_session_token(token) if token else None
    if not payload:
        return None
    user = db.get(User, str(payload.get("uid", "")))
    if not user or not user.active:
        return None
    if canonical_role(user.role) != canonical_role(str(payload.get("role", ""))):
        return None
    request.state.user = user
    return user


def user_public(user: User) -> dict:
    role = canonical_role(user.role)
    return {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "role": role,
        "role_label": ROLE_LABELS.get(role, role),
    }


def record_access_denied(
    db: Session,
    request: Request,
    user: User,
    required_roles: tuple[str, ...],
    *,
    action: str = "rbac.denied",
) -> None:
    trace_id = f"trc_denied_{uuid.uuid4().hex[:12]}"
    event = AuditEvent(
        id=f"aud_{uuid.uuid4().hex[:16]}",
        trace_id=trace_id,
        case_id=None,
        actor_type="human",
        actor_id=user.id,
        actor_role=canonical_role(user.role),
        action=action,
        object_type="endpoint",
        object_id=f"{request.method} {request.url.path}",
        payload_json={
            "required_roles": list(required_roles),
            "actual_role": canonical_role(user.role),
            "result": "denied",
        },
    )
    db.add(event)
    db.commit()


def require_roles(*allowed_roles: str) -> Callable:
    normalized = tuple(dict.fromkeys(canonical_role(role) for role in allowed_roles))

    def dependency(
        request: Request,
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        if canonical_role(user.role) not in normalized:
            record_access_denied(db, request, user, normalized)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"当前角色 {ROLE_LABELS.get(canonical_role(user.role), user.role)} "
                    "无权执行该操作"
                ),
            )
        return user

    return dependency


def require_any_authenticated(
    user: User = Depends(get_current_user),
) -> User:
    return user
