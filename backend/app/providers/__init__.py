from __future__ import annotations

import json
from typing import Any

from ..config import get_settings
from .base import (
    ConfigValidation,
    ProviderAdapter,
    ProviderError,
    ProviderNotConfigured,
    ProviderResult,
    ProviderTimeout,
)
from .platforms import PLATFORM_ADAPTERS
from .simulator import LocalSimulator, sign_webhook, verify_hmac_signature


PROVIDER_ORDER = (
    "local_simulator",
    "stripe",
    "paypal",
    "adyen",
    "airwallex",
    "checkout_com",
)


def _credentials() -> dict[str, dict[str, Any]]:
    settings = get_settings()
    try:
        loaded = json.loads(settings.provider_credentials_json or "{}")
        return loaded if isinstance(loaded, dict) else {}
    except json.JSONDecodeError:
        return {}


def get_adapter(provider_id: str, *, db=None) -> ProviderAdapter:
    normalized = (provider_id or "").strip().lower().replace(".", "_").replace("-", "_")
    if normalized in {"local", "simulator", "local_simulator"}:
        settings = get_settings()
        adapter = LocalSimulator(
            {"webhook_secret": settings.webhook_secret},
            secret=settings.webhook_secret,
        )
        if db is not None:
            adapter.db = db  # type: ignore[attr-defined]
        return adapter
    adapter_cls = PLATFORM_ADAPTERS.get(normalized)
    if not adapter_cls:
        raise ProviderError(
            kind="invalid_request",
            code="unknown_provider",
            message=f"Unknown payment provider: {provider_id}",
        )
    return adapter_cls(_credentials().get(normalized, {}))


def provider_catalog() -> list[dict[str, Any]]:
    catalog: list[dict[str, Any]] = []
    for provider_id in PROVIDER_ORDER:
        adapter = get_adapter(provider_id)
        validation = adapter.validate_config()
        capabilities = adapter.capabilities()
        is_local = adapter.kind == "local_simulator"
        catalog.append(
            {
                **capabilities,
                "key": provider_id,
                "verified": is_local,
                "real_verified": False,
                "credential_status": "local_configured" if is_local else (
                    "missing_credentials" if validation.missing else "configuration_present"
                ),
                "validation_status": validation.validation_status,
                "sandbox_status": validation.sandbox_status,
                "status": "healthy" if is_local else "unverified",
                "channel_health": "healthy" if is_local else "unverified",
                "operation_mode": "local_execution" if is_local else "adapter_contract_only",
                "external_dispatch_enabled": False,
                "missing_credentials": validation.missing,
                "capability_probe": {
                    "ok": is_local,
                    "status": "verified_local_simulator" if is_local else "unverified",
                },
                "config_validation": validation.as_dict(),
                "health": adapter.health(),
                "contract_test_status": "available" if not is_local else "verified",
            }
        )
    return catalog


def provider_by_id(provider_id: str) -> dict[str, Any]:
    for item in provider_catalog():
        if item["id"] == provider_id or item["key"] == provider_id:
            return item
    raise KeyError(provider_id)


__all__ = [
    "ConfigValidation",
    "LocalSimulator",
    "PROVIDER_ORDER",
    "ProviderAdapter",
    "ProviderError",
    "ProviderNotConfigured",
    "ProviderResult",
    "ProviderTimeout",
    "get_adapter",
    "provider_by_id",
    "provider_catalog",
    "sign_webhook",
    "verify_hmac_signature",
]
