from __future__ import annotations

import importlib
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text

from .config import get_settings
from .db import SessionLocal, init_db
from .domain.errors import DomainError
from .domain.ledger import trial_balance
from .domain.seed import seed_demo
from .models import User
from .routes import auth, cases, finance, ops, webhooks
from .services.audit import lock_for


def _ensure_seeded() -> None:
    settings = get_settings()
    if not settings.auto_seed:
        return
    with lock_for("startup:seed"):
        with SessionLocal() as db:
            if db.scalar(select(User.id).limit(1)) is None:
                seed_demo(db, run_initial_reconciliation=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    _ensure_seeded()
    yield


def _include_agent_router(app: FastAPI) -> None:
    for module_name in ("app.agent.router", "app.agent.routes"):
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            if exc.name == module_name:
                continue
            raise
        agent_router = getattr(module, "router", None)
        if agent_router is not None:
            app.include_router(agent_router)
            return


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "SYNTHETIC 本地支付售后 Agent Demo API。"
            "除已配置的 Agnes 模型接口和本地 MCP 协议外，不调用真实支付或财务服务。"
        ),
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition"],
    )

    @application.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @application.exception_handler(DomainError)
    async def handle_domain_error(_request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": exc.message,
                "message": exc.message,
                "code": exc.code,
                "details": exc.details,
            },
        )

    def health_response() -> JSONResponse:
        try:
            with SessionLocal() as db:
                db.execute(text("SELECT 1"))
                balance = trial_balance(db)
                seeded = bool(db.scalar(select(func.count()).select_from(User)))
            ok = bool(balance["balanced"])
            body = {
                "status": "ok" if ok else "degraded",
                "ok": ok,
                "version": settings.app_version,
                "demo_model": settings.demo_model,
                "model": (
                    settings.agnes_model
                    if settings.demo_model == "agnes"
                    else "Demo Script"
                ),
                "mode": "local",
                "data": "SYNTHETIC",
                "payment_mode": "Local Simulator",
                "external_payment_verified": False,
                "cloud_deployment": "not_verified",
                "checks": {
                    "database": "ok",
                    "ledger": balance["status"],
                    "ledger_balanced": balance["balanced"],
                    "seeded": seeded,
                },
            }
            return JSONResponse(status_code=200 if ok else 503, content=body)
        except Exception:
            return JSONResponse(
                status_code=503,
                content={
                    "status": "unavailable",
                    "ok": False,
                    "version": settings.app_version,
                    "demo_model": settings.demo_model,
                    "mode": "local",
                    "checks": {
                        "database": "error",
                        "ledger": "unknown",
                        "ledger_balanced": False,
                    },
                },
            )

    @application.get("/", include_in_schema=False)
    def root() -> dict:
        return {
            "name": settings.app_name,
            "version": settings.app_version,
            "status": "ok",
            "docs": "/docs",
            "health": "/health",
            "data": "SYNTHETIC",
            "local_only": True,
        }

    @application.get("/health", tags=["health"])
    def health() -> JSONResponse:
        return health_response()

    @application.get("/api/health", tags=["health"])
    def api_health() -> JSONResponse:
        return health_response()

    application.include_router(auth.router)
    application.include_router(cases.router)
    application.include_router(finance.router)
    application.include_router(ops.router)
    application.include_router(webhooks.router)
    _include_agent_router(application)
    return application


app = create_app()
