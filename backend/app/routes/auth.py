from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlalchemy import func, select

from ..auth import (
    canonical_role,
    create_session_token,
    get_optional_user,
    user_public,
    verify_password,
)
from ..config import get_settings
from ..models import User
from ..schemas import LoginRequest
from ..services.audit import mask_email, new_id, record_audit
from .deps import AuthUser, DbSession


router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login")
def login(payload: LoginRequest, response: Response, db: DbSession) -> dict:
    settings = get_settings()
    email = payload.email.strip().lower()
    user = db.scalar(select(User).where(func.lower(User.email) == email))
    authenticated = bool(
        user and user.active and verify_password(payload.password, user.password_hash)
    )
    if not authenticated:
        record_audit(
            db,
            trace_id=new_id("trc", 14),
            action="auth.login_failed",
            object_type="session",
            object_id="local",
            actor_type="anonymous",
            actor_id="anonymous",
            actor_role="anonymous",
            payload={
                "email": mask_email(email),
                "result": "denied",
                "reason": "invalid_credentials_or_inactive_account",
            },
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="邮箱或密码不正确，或账号已停用",
        )

    token = create_session_token(user)
    response.set_cookie(
        key=settings.cookie_name,
        value=token,
        max_age=settings.session_max_age_seconds,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    public = user_public(user)
    record_audit(
        db,
        trace_id=new_id("trc", 14),
        action="auth.login_succeeded",
        object_type="session",
        object_id=user.id,
        actor_type="human",
        actor_id=user.id,
        actor_role=canonical_role(user.role),
        payload={
            "email": mask_email(user.email),
            "role": canonical_role(user.role),
            "session_max_age_seconds": settings.session_max_age_seconds,
        },
    )
    db.commit()
    return {"user": public, "role": public["role"]}


@router.post("/logout")
def logout(request: Request, response: Response, db: DbSession) -> dict:
    settings = get_settings()
    user = get_optional_user(request, db)
    if user:
        record_audit(
            db,
            trace_id=new_id("trc", 14),
            action="auth.logout",
            object_type="session",
            object_id=user.id,
            actor_type="human",
            actor_id=user.id,
            actor_role=canonical_role(user.role),
            payload={"result": "logged_out"},
        )
        db.commit()
    response.delete_cookie(
        key=settings.cookie_name,
        path="/",
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "logged_out": True}


@router.get("/me")
def me(user: AuthUser) -> dict:
    public = user_public(user)
    return {"user": public, "role": public["role"]}
