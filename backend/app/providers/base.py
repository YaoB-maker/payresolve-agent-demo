from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


class ProviderError(Exception):
    def __init__(
        self,
        *,
        kind: str,
        code: str,
        message: str,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.code = code
        self.message = message
        self.retryable = retryable

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }


class ProviderNotConfigured(ProviderError):
    def __init__(self, provider: str, missing: list[str]) -> None:
        super().__init__(
            kind="configuration_error",
            code="provider_not_configured",
            message=(
                f"{provider} adapter is installed, but test credentials are missing: "
                f"{', '.join(missing)}. Real sandbox verification is unverified."
            ),
            retryable=False,
        )
        self.provider = provider
        self.missing = missing


class ProviderTimeout(ProviderError):
    def __init__(self, operation: str) -> None:
        super().__init__(
            kind="unknown",
            code="response_timeout",
            message=f"Channel accepted or may have accepted {operation}, but the response timed out.",
            retryable=False,
        )


@dataclass
class ConfigValidation:
    valid: bool
    provider: str
    configured: bool
    missing: list[str] = field(default_factory=list)
    validation_status: str = "unverified"
    sandbox_status: str = "unverified"
    message: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "configured": self.configured,
            "missing": self.missing,
            "validation_status": self.validation_status,
            "sandbox_status": self.sandbox_status,
            "message": self.message,
        }


@dataclass
class ProviderResult:
    external_id: str
    status: str
    raw: dict[str, Any] = field(default_factory=dict)


class ProviderAdapter(ABC):
    provider_id: str
    display_name: str
    kind: str
    required_config: tuple[str, ...] = ()
    capabilities_matrix: dict[str, Any] = {}

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = config or {}

    @abstractmethod
    def validate_config(self) -> ConfigValidation:
        raise NotImplementedError

    def capabilities(self) -> dict[str, Any]:
        return {
            "id": self.provider_id,
            "name": self.display_name,
            "kind": self.kind,
            **self.capabilities_matrix,
        }

    def health(self) -> dict[str, Any]:
        validation = self.validate_config()
        return {
            "status": "healthy" if validation.valid else "unverified",
            "validation": validation.as_dict(),
            "real_traffic": False,
        }

    def normalize_error(self, code: str | None = None, message: str = "") -> ProviderError:
        normalized = (code or "").strip().lower()
        mapping = {
            "authentication_required": ("needs_action", False),
            "requires_action": ("needs_action", False),
            "3ds_required": ("needs_action", False),
            "card_declined_temporary": ("temporary_decline", True),
            "insufficient_funds": ("temporary_decline", True),
            "rate_limited": ("rate_limited", True),
            "server_error": ("temporary_decline", True),
            "timeout": ("unknown", False),
            "card_declined": ("permanent_decline", False),
            "expired_card": ("permanent_decline", False),
            "fraud_blocked": ("risk_block", False),
            "risk_blocked": ("risk_block", False),
            "invalid_request": ("invalid_request", False),
        }
        kind, retryable = mapping.get(normalized, ("unknown", False))
        return ProviderError(
            kind=kind,
            code=normalized or "unknown_error",
            message=message or f"{self.display_name} returned {normalized or 'an unknown error'}",
            retryable=retryable,
        )

    @abstractmethod
    def create_payment(self, **kwargs: Any) -> ProviderResult:
        raise NotImplementedError

    @abstractmethod
    def capture_payment(self, external_id: str, **kwargs: Any) -> ProviderResult:
        raise NotImplementedError

    @abstractmethod
    def create_refund(self, **kwargs: Any) -> ProviderResult:
        raise NotImplementedError

    @abstractmethod
    def query_refund(self, external_id: str, **kwargs: Any) -> ProviderResult:
        raise NotImplementedError

    @abstractmethod
    def verify_webhook(
        self,
        *,
        payload: bytes,
        signature: str,
        timestamp: str,
        secret: str,
        tolerance_seconds: int = 300,
    ) -> bool:
        raise NotImplementedError

    @abstractmethod
    def settlement_records(self, **kwargs: Any) -> list[dict[str, Any]]:
        raise NotImplementedError
