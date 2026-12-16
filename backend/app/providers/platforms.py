from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any

from .base import ConfigValidation, ProviderAdapter, ProviderNotConfigured, ProviderResult


COMMON_CAPABILITIES = {
    "refund_supported": True,
    "query_supported": True,
    "webhook_supported": True,
    "subscriptions_supported": True,
    "disputes_supported": True,
    "settlement_supported": True,
}


class PlatformAdapter(ProviderAdapter):
    """Switchable real-platform contract.

    No network requests are made. Without explicit credentials, operations fail closed
    with a configuration error and remain marked unverified.
    """

    kind = "platform"
    required_config = ("api_key", "webhook_secret", "merchant_id")

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        super().__init__(config)
        self.real_requests_enabled = False

    def validate_config(self) -> ConfigValidation:
        missing = [
            key
            for key in self.required_config
            if not str(self.config.get(key, "")).strip()
        ]
        configured = not missing
        return ConfigValidation(
            valid=False,
            provider=self.provider_id,
            configured=configured,
            missing=missing,
            validation_status="configuration_present_sandbox_unverified",
            sandbox_status="unverified",
            message=(
                "Adapter contract is available; real sandbox execution remains unverified because "
                "the demo never dispatches external payment traffic."
                if configured
                else "Test credentials are missing; only adapter contract checks are available."
            ),
        )

    def _guard(self) -> None:
        validation = self.validate_config()
        if not validation.configured:
            raise ProviderNotConfigured(self.provider_id, validation.missing)
        raise ProviderNotConfigured(
            self.provider_id,
            ["external_dispatch_disabled_for_local_demo"],
        )

    def create_payment(self, **kwargs: Any) -> ProviderResult:
        self._guard()
        raise AssertionError("unreachable")

    def capture_payment(self, external_id: str, **kwargs: Any) -> ProviderResult:
        self._guard()
        raise AssertionError("unreachable")

    def create_refund(self, **kwargs: Any) -> ProviderResult:
        self._guard()
        raise AssertionError("unreachable")

    def query_refund(self, external_id: str, **kwargs: Any) -> ProviderResult:
        self._guard()
        raise AssertionError("unreachable")

    def verify_webhook(
        self,
        *,
        payload: bytes,
        signature: str,
        timestamp: str,
        secret: str,
        tolerance_seconds: int = 300,
    ) -> bool:
        if not signature or not timestamp or not secret:
            return False
        try:
            timestamp_value = int(timestamp)
        except ValueError:
            return False
        if abs(int(time.time()) - timestamp_value) > tolerance_seconds:
            return False
        signed = timestamp.encode("ascii") + b"." + payload
        expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
        candidate = signature.strip()
        if candidate.startswith("sha256="):
            candidate = candidate[7:]
        return hmac.compare_digest(candidate, expected)

    def settlement_records(self, **kwargs: Any) -> list[dict[str, Any]]:
        self._guard()
        return []


class StripeAdapter(PlatformAdapter):
    provider_id = "stripe"
    display_name = "Stripe"
    required_config = ("secret_key", "webhook_secret", "account_id")
    capabilities_matrix = {
        **COMMON_CAPABILITIES,
        "regions": ["US", "EU", "FR", "GB", "CA", "AU", "SG"],
        "currencies": ["USD", "EUR", "GBP", "CAD", "AUD", "SGD"],
        "card_schemes": ["visa", "mastercard", "amex"],
        "three_ds": True,
        "partial_refund": True,
        "zero_downtime_failover": True,
        "settlement_currencies": ["USD", "EUR", "GBP", "AUD"],
        "pricing": {
            "percent_bps": 290,
            "fixed_minor_usd": 30,
            "settlement_fee_bps": 100,
        },
        "sandbox": "test_mode",
    }


class PayPalAdapter(PlatformAdapter):
    provider_id = "paypal"
    display_name = "PayPal"
    required_config = ("client_id", "client_secret", "webhook_id")
    capabilities_matrix = {
        **COMMON_CAPABILITIES,
        "regions": ["US", "EU", "FR", "GB", "AU"],
        "currencies": ["USD", "EUR", "GBP", "AUD", "CAD"],
        "card_schemes": ["visa", "mastercard", "amex"],
        "three_ds": True,
        "partial_refund": True,
        "zero_downtime_failover": True,
        "settlement_currencies": ["USD", "EUR", "GBP", "AUD"],
        "pricing": {
            "percent_bps": 349,
            "fixed_minor_usd": 49,
            "settlement_fee_bps": 120,
        },
        "sandbox": "sandbox",
    }


class AdyenAdapter(PlatformAdapter):
    provider_id = "adyen"
    display_name = "Adyen"
    required_config = ("api_key", "merchant_account", "hmac_key")
    capabilities_matrix = {
        **COMMON_CAPABILITIES,
        "regions": ["US", "EU", "FR", "GB", "AU", "HK", "SG"],
        "currencies": ["USD", "EUR", "GBP", "AUD", "HKD", "SGD"],
        "card_schemes": ["visa", "mastercard", "amex", "unionpay"],
        "three_ds": True,
        "partial_refund": True,
        "zero_downtime_failover": True,
        "settlement_currencies": ["USD", "EUR", "GBP", "AUD", "HKD", "SGD"],
        "pricing": {
            "percent_bps": 250,
            "fixed_minor_usd": 20,
            "settlement_fee_bps": 80,
        },
        "sandbox": "test_environment",
    }


class AirwallexAdapter(PlatformAdapter):
    provider_id = "airwallex"
    display_name = "Airwallex"
    required_config = ("client_id", "api_key", "webhook_secret")
    capabilities_matrix = {
        **COMMON_CAPABILITIES,
        "regions": ["US", "EU", "FR", "GB", "AU", "HK", "SG", "CN"],
        "currencies": ["USD", "EUR", "GBP", "AUD", "HKD", "SGD", "CNY"],
        "card_schemes": ["visa", "mastercard", "unionpay"],
        "three_ds": True,
        "partial_refund": True,
        "zero_downtime_failover": True,
        "settlement_currencies": ["USD", "EUR", "GBP", "AUD", "HKD", "SGD", "CNY"],
        "pricing": {
            "percent_bps": 240,
            "fixed_minor_usd": 20,
            "settlement_fee_bps": 90,
        },
        "sandbox": "sandbox",
    }


class CheckoutComAdapter(PlatformAdapter):
    provider_id = "checkout_com"
    display_name = "Checkout.com"
    required_config = ("secret_key", "processing_channel_id", "webhook_secret")
    capabilities_matrix = {
        **COMMON_CAPABILITIES,
        "regions": ["US", "EU", "FR", "GB", "AU", "HK"],
        "currencies": ["USD", "EUR", "GBP", "AUD", "HKD"],
        "card_schemes": ["visa", "mastercard", "amex"],
        "three_ds": True,
        "partial_refund": True,
        "zero_downtime_failover": True,
        "settlement_currencies": ["USD", "EUR", "GBP", "AUD", "HKD"],
        "pricing": {
            "percent_bps": 280,
            "fixed_minor_usd": 25,
            "settlement_fee_bps": 95,
        },
        "sandbox": "sandbox",
    }


PLATFORM_ADAPTERS: dict[str, type[PlatformAdapter]] = {
    "stripe": StripeAdapter,
    "paypal": PayPalAdapter,
    "adyen": AdyenAdapter,
    "airwallex": AirwallexAdapter,
    "checkout_com": CheckoutComAdapter,
}
