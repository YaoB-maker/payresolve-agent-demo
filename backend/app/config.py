from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BACKEND_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "PayResolve Agent"
    app_version: str = "1.0.0"
    environment: str = "local"
    database_url: str = f"sqlite:///{(DATA_DIR / 'payresolve.db').as_posix()}"
    session_secret: str = "local-demo-session-secret-change-me"
    session_max_age_seconds: int = 12 * 60 * 60
    cookie_name: str = "payresolve_session"
    cookie_secure: bool = False
    webhook_secret: str = "local-demo-webhook-secret"
    webhook_tolerance_seconds: int = 300
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173,http://127.0.0.1:4173"
    demo_model: str = "script"
    payment_mode: str = "local_simulator"
    provider_credentials_json: str = "{}"
    agnes_base_url: str = "https://api.agnes-ai.cn/v1"
    agnes_model: str = "agnes-3.0-flash"
    agnes_api_key: str = ""
    agnes_key_file: str = ""
    agnes_timeout_seconds: float = 45.0
    enable_real_model: bool = False
    redis_url: str = "redis://localhost:6379/0"
    queue_mode: str = "inline"
    auto_seed: bool = True
    backup_dir: str = ""
    worker_poll_seconds: float = 2.0
    worker_once: bool = False
    auto_reconcile_enabled: bool = True
    feature_cloud_template: bool = True
    api_prefix: str = "/api"
    auto_refund_threshold_minor: int = 5000
    case_max_steps: int = 16
    case_max_seconds: int = 90

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def resolved_backup_dir(self) -> Path:
        return Path(self.backup_dir).expanduser() if self.backup_dir else DATA_DIR / "backups"

    @property
    def public_mode(self) -> dict[str, str | bool]:
        return {
            "environment": self.environment,
            "data": "SYNTHETIC",
            "payment_mode": self.payment_mode,
            "model_mode": self.demo_model,
            "model_name": self.agnes_model if self.demo_model == "agnes" else "Demo Script",
            "model_configured": bool(self.agnes_api_key) or bool(self.agnes_key_file),
            "real_model_enabled": self.enable_real_model,
            "external_payment_verified": False,
            "cloud_deployment": "not_verified",
        }


@lru_cache()
def get_settings() -> Settings:
    return Settings()


def is_truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


os.environ.setdefault("PYTHONHASHSEED", "0")
