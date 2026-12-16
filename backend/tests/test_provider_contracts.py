from __future__ import annotations

import hashlib
import hmac
import time

import pytest

from app.providers import (
    PROVIDER_ORDER,
    ProviderError,
    ProviderNotConfigured,
    get_adapter,
    provider_catalog,
)
from app.providers.base import ProviderTimeout
from app.providers.platforms import (
    PLATFORM_ADAPTERS,
    AdyenAdapter,
    AirwallexAdapter,
    CheckoutComAdapter,
    PayPalAdapter,
    StripeAdapter,
)


PLATFORM_CASES = [
    (StripeAdapter, "stripe", "Stripe", ("secret_key", "webhook_secret", "account_id")),
    (PayPalAdapter, "paypal", "PayPal", ("client_id", "client_secret", "webhook_id")),
    (AdyenAdapter, "adyen", "Adyen", ("api_key", "merchant_account", "hmac_key")),
    (AirwallexAdapter, "airwallex", "Airwallex", ("client_id", "api_key", "webhook_secret")),
    (
        CheckoutComAdapter,
        "checkout_com",
        "Checkout.com",
        ("secret_key", "processing_channel_id", "webhook_secret"),
    ),
]


def _signed(payload: bytes, timestamp: str, secret: str) -> str:
    message = timestamp.encode("ascii") + b"." + payload
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


@pytest.mark.parametrize("adapter_cls,provider_id,display_name,required", PLATFORM_CASES)
def test_platform_adapter_identity_and_validation_contracts(
    adapter_cls,
    provider_id,
    display_name,
    required,
):
    adapter = adapter_cls({})
    assert adapter.provider_id == provider_id
    assert adapter.display_name == display_name
    assert adapter.kind == "platform"
    assert adapter.required_config == required
    assert adapter.real_requests_enabled is False

    missing = adapter.validate_config()
    assert missing.valid is False
    assert missing.configured is False
    assert missing.missing == list(required)
    assert missing.sandbox_status == "unverified"
    assert missing.provider == provider_id

    partial_config = {key: "configured" for key in required[:-1]}
    partial = adapter_cls(partial_config).validate_config()
    assert partial.configured is False
    assert partial.missing == [required[-1]]
    assert partial.valid is False

    complete_config = {key: "configured" for key in required}
    complete_adapter = adapter_cls(complete_config)
    complete = complete_adapter.validate_config()
    assert complete.configured is True
    assert complete.valid is False
    assert complete.missing == []
    assert complete.validation_status == "configuration_present_sandbox_unverified"
    assert complete.sandbox_status == "unverified"
    assert complete_adapter.health()["status"] == "unverified"
    assert complete_adapter.health()["real_traffic"] is False

    capabilities = complete_adapter.capabilities()
    assert capabilities["id"] == provider_id
    assert capabilities["name"] == display_name
    assert capabilities["kind"] == "platform"
    assert capabilities["regions"]
    assert capabilities["currencies"]
    assert capabilities["card_schemes"]
    assert capabilities["settlement_currencies"]
    assert capabilities["pricing"]["percent_bps"] > 0
    assert capabilities["pricing"]["fixed_minor_usd"] >= 0
    assert capabilities["pricing"]["settlement_fee_bps"] >= 0
    assert capabilities["refund_supported"] is True
    assert capabilities["query_supported"] is True
    assert capabilities["webhook_supported"] is True
    assert capabilities["settlement_supported"] is True


@pytest.mark.parametrize("adapter_cls,provider_id,_display_name,required", PLATFORM_CASES)
def test_platform_external_operations_fail_closed(
    adapter_cls,
    provider_id,
    _display_name,
    required,
):
    missing_adapter = adapter_cls({})
    complete_adapter = adapter_cls({key: "configured" for key in required})
    operations = [
        ("create_payment", (), {}),
        ("capture_payment", ("pi_external",), {}),
        ("create_refund", (), {}),
        ("query_refund", ("re_external",), {}),
        ("settlement_records", (), {}),
    ]
    for method_name, args, kwargs in operations:
        for adapter, expected_missing in [
            (missing_adapter, list(required)),
            (complete_adapter, ["external_dispatch_disabled_for_local_demo"]),
        ]:
            with pytest.raises(ProviderNotConfigured) as exc:
                getattr(adapter, method_name)(*args, **kwargs)
            assert exc.value.provider == provider_id
            assert exc.value.code == "provider_not_configured"
            assert exc.value.kind == "configuration_error"
            assert exc.value.retryable is False
            assert exc.value.missing == expected_missing
            assert "unverified" in exc.value.message


@pytest.mark.parametrize("adapter_cls,provider_id,_display_name,_required", PLATFORM_CASES)
def test_platform_webhook_signature_contract(adapter_cls, provider_id, _display_name, _required):
    adapter = adapter_cls({})
    payload = b'{"event_id":"evt_contract_1","type":"refund.succeeded"}'
    timestamp = str(int(time.time()))
    secret = "sandbox-contract-secret"
    signature = _signed(payload, timestamp, secret)

    assert adapter.verify_webhook(
        payload=payload,
        signature=signature,
        timestamp=timestamp,
        secret=secret,
    )
    assert adapter.verify_webhook(
        payload=payload,
        signature=f"sha256={signature}",
        timestamp=timestamp,
        secret=secret,
    )
    assert not adapter.verify_webhook(
        payload=payload + b" ",
        signature=signature,
        timestamp=timestamp,
        secret=secret,
    )
    assert not adapter.verify_webhook(
        payload=payload,
        signature=signature,
        timestamp=timestamp,
        secret="wrong-secret",
    )
    assert not adapter.verify_webhook(
        payload=payload,
        signature=signature,
        timestamp=str(int(time.time()) - 301),
        secret=secret,
        tolerance_seconds=300,
    )
    assert not adapter.verify_webhook(
        payload=payload,
        signature="",
        timestamp=timestamp,
        secret=secret,
    )
    assert not adapter.verify_webhook(
        payload=payload,
        signature=signature,
        timestamp="not-a-timestamp",
        secret=secret,
    )


@pytest.mark.parametrize(
    "code,expected_kind,expected_retryable",
    [
        ("authentication_required", "needs_action", False),
        ("requires_action", "needs_action", False),
        ("3ds_required", "needs_action", False),
        ("card_declined_temporary", "temporary_decline", True),
        ("insufficient_funds", "temporary_decline", True),
        ("rate_limited", "rate_limited", True),
        ("server_error", "temporary_decline", True),
        ("timeout", "unknown", False),
        ("card_declined", "permanent_decline", False),
        ("expired_card", "permanent_decline", False),
        ("fraud_blocked", "risk_block", False),
        ("risk_blocked", "risk_block", False),
        ("invalid_request", "invalid_request", False),
        ("something_new", "unknown", False),
    ],
)
def test_platform_error_normalization(code, expected_kind, expected_retryable):
    error = StripeAdapter({}).normalize_error(code, "provider message")
    assert isinstance(error, ProviderError)
    assert error.kind == expected_kind
    assert error.code == code
    assert error.retryable is expected_retryable
    assert error.as_dict()["message"] == "provider message"
    assert ProviderTimeout("refund").as_dict() == {
        "kind": "unknown",
        "code": "response_timeout",
        "message": "Channel accepted or may have accepted refund, but the response timed out.",
        "retryable": False,
    }


def test_provider_catalog_and_registry_contract():
    assert tuple(PLATFORM_ADAPTERS) == ("stripe", "paypal", "adyen", "airwallex", "checkout_com")
    assert PROVIDER_ORDER == ("local_simulator", *PLATFORM_ADAPTERS)

    catalog = provider_catalog()
    assert len(catalog) == 6
    by_id = {item["id"]: item for item in catalog}
    assert by_id["local_simulator"]["verified"] is True
    assert by_id["local_simulator"]["status"] == "healthy"
    for provider_id in PLATFORM_ADAPTERS:
        item = by_id[provider_id]
        assert item["verified"] is False
        assert item["real_verified"] is False
        assert item["status"] == "unverified"
        assert item["sandbox_status"] == "unverified"
        assert item["external_dispatch_enabled"] is False
        assert item["operation_mode"] == "adapter_contract_only"
        assert item["contract_test_status"] == "available"
        assert set(item["missing_credentials"]) == set(
            PLATFORM_ADAPTERS[provider_id].required_config
        )

    adapter = get_adapter("Checkout.com")
    assert isinstance(adapter, CheckoutComAdapter)
    with pytest.raises(ProviderError) as exc:
        get_adapter("unknown_pay")
    assert exc.value.kind == "invalid_request"
    assert exc.value.code == "unknown_provider"
    assert exc.value.retryable is False
