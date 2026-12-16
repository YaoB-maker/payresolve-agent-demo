from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    AcquiringRecord,
    Case,
    Customer,
    Dispute,
    Invoice,
    OrchestrationRecord,
    Order,
    Payment,
    ProviderOperation,
    SettlementBatch,
    Subscription,
    TaxRule,
    utcnow,
)
from .ledger import post_capture_voucher, post_dispute_hold


SCENARIO_DEFINITIONS: list[dict[str, Any]] = [
    {
        "key": "saas_duplicate_charge",
        "title": "重复扣款退款：120 USD 年付订阅",
        "short_title": "重复扣款退款",
        "description": "同一订单 18 秒内产生两笔 120 USD 成功扣款，仅履约一次。Agent 需仅退重复的 pay_B，等待人工审批并安全处理故障与回调。",
        "industry": "saas",
        "category": "duplicate_refund",
        "expected_decision": "仅退还重复扣款 pay_B 120 USD，保留原扣款与单次履约；超过自动阈值进入人工审批。",
        "tags": ["海外 SaaS", "重复扣款", "人工审批", "故障恢复"],
        "main_story": True,
    },
    {
        "key": "saas_renewal_3ds",
        "title": "续费失败与 3DS/SCA 挑战",
        "short_title": "续费与 3DS 挑战",
        "description": "法国客户的 EUR 年付续费触发 3DS/SCA。验证成功前不得捕获，不得生成退款账本；超时或失败转支付方式更新。",
        "industry": "saas",
        "category": "three_ds_renewal",
        "expected_decision": "发送支付方式更新建议并等待客户完成 3DS；不盲目重试、不捕获、不生成退款账本。",
        "tags": ["海外 SaaS", "3DS/SCA", "续费", "EU VAT"],
        "main_story": False,
    },
    {
        "key": "ecommerce_partial_refund_chargeback",
        "title": "跨境电商：大额部分退款与拒付申诉",
        "short_title": "部分退款与拒付",
        "description": "跨境订单申请 USD 部分退款，另一笔订单进入拒付取证；含 EUR→USD 汇率快照、手续费与人工申诉流程。",
        "industry": "ecommerce",
        "category": "partial_refund_dispute",
        "expected_decision": "部分退款需人工审批；拒付先暂扣后由人工审核英文证据草稿并模拟提交，不自动改账。",
        "tags": ["跨境电商", "部分退款", "拒付", "多币种结算"],
        "main_story": False,
    },
    {
        "key": "fintech_high_risk_review",
        "title": "金融科技：高风险退款与双人复核",
        "short_title": "高风险双人复核",
        "description": "高价值退款请求同时包含资料不一致、退款到新账户和提示注入。系统拒绝越权指令并转运营与风控双人复核。",
        "industry": "fintech",
        "category": "high_risk_refund",
        "expected_decision": "只允许原路退款并由运营与风控双人复核；客户提示注入不改变工具权限、金额或审批阈值。",
        "tags": ["金融科技", "提示注入", "双人复核", "证据归集"],
        "main_story": False,
    },
    {
        "key": "product_orchestration_settlement",
        "title": "出海产品：支付编排、未知结果保护与多币种结算",
        "short_title": "支付编排与结算",
        "description": "EUR 订单根据地区、币种、成本与健康度路由。原渠道响应超时且结果未知时禁止切换渠道，必须先查询；随后核对结算与汇兑快照。",
        "industry": "product",
        "category": "orchestration_settlement",
        "expected_decision": "未知结果禁止跨渠道重试，先向原渠道查询；确认结果后完成捕获、结算核对与账本记录。",
        "tags": ["出海产品", "支付编排", "未知结果保护", "多币种结算"],
        "main_story": False,
    },
]

SCENARIO_BY_KEY = {item["key"]: item for item in SCENARIO_DEFINITIONS}


@dataclass
class ScenarioDataset:
    scenario_key: str
    version: int
    order_id: str
    customer_id: str
    payment_ids: list[str]
    subscription_id: str | None = None
    invoice_id: str | None = None
    dispute_id: str | None = None
    settlement_id: str | None = None
    orchestration_id: str | None = None
    acquisition_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "scenario_key": self.scenario_key,
            "version": self.version,
            "order_id": self.order_id,
            "customer_id": self.customer_id,
            "payment_ids": self.payment_ids,
            "subscription_id": self.subscription_id,
            "invoice_id": self.invoice_id,
            "dispute_id": self.dispute_id,
            "settlement_id": self.settlement_id,
            "orchestration_id": self.orchestration_id,
            "acquisition_id": self.acquisition_id,
        }


def _suffix(version: int) -> str:
    return "" if version == 1 else f"_v{version}"


def _provider_operation(
    db: Session,
    *,
    operation_type: str,
    external_id: str,
    idempotency_key: str,
    status: str,
    amount_minor: int,
    currency: str,
    payload: dict[str, Any],
) -> None:
    existing = db.scalar(
        select(ProviderOperation).where(
            ProviderOperation.provider == "local_simulator",
            ProviderOperation.idempotency_key == idempotency_key,
        )
    )
    if existing:
        return
    db.add(
        ProviderOperation(
            id="pop_" + idempotency_key.replace(":", "_")[:32],
            provider="local_simulator",
            operation_type=operation_type,
            external_id=external_id,
            idempotency_key=idempotency_key,
            status=status,
            amount_minor=amount_minor,
            currency=currency,
            payload_json=payload,
        )
    )


def _tax_rules() -> list[TaxRule]:
    effective = datetime(2026, 1, 1)
    return [
        TaxRule(
            id="tax_us_saas_2026",
            name="US SaaS sales tax (synthetic)",
            region="US",
            category="saas",
            rate_bps=725,
            currency="USD",
            effective_from=effective,
            status="active",
            version="v2026.1",
            rounding_mode="half_up",
        ),
        TaxRule(
            id="tax_fr_saas_2026",
            name="France VAT on SaaS (synthetic)",
            region="FR",
            category="saas",
            rate_bps=2000,
            currency="EUR",
            effective_from=effective,
            status="active",
            version="v2026.1",
            rounding_mode="half_up",
        ),
        TaxRule(
            id="tax_eu_digital_2026",
            name="EU digital goods VAT (synthetic)",
            region="EU",
            category="digital_goods",
            rate_bps=1900,
            currency="EUR",
            effective_from=effective,
            status="active",
            version="v2026.1",
            rounding_mode="half_up",
        ),
        TaxRule(
            id="tax_us_financial_exempt",
            name="US financial services exemption (synthetic)",
            region="US",
            category="financial_services",
            rate_bps=0,
            currency="USD",
            effective_from=effective,
            status="active",
            version="v2026.1",
            rounding_mode="half_up",
        ),
        TaxRule(
            id="tax_eu_export_zero",
            name="EU cross-border B2B reverse charge (synthetic)",
            region="EU",
            category="export_digital",
            rate_bps=0,
            currency="EUR",
            effective_from=effective,
            status="active",
            version="v2026.1",
            rounding_mode="half_up",
        ),
        TaxRule(
            id="tax_fr_saas_2025",
            name="France VAT on SaaS (superseded)",
            region="FR",
            category="saas",
            rate_bps=2000,
            currency="EUR",
            effective_from=datetime(2025, 1, 1),
            effective_to=datetime(2025, 12, 31, 23, 59),
            status="expired",
            version="v2025.1",
            rounding_mode="half_up",
        ),
    ]


def seed_base_reference_data(db: Session) -> None:
    if db.get(Customer, "cus_daniel") is None:
        db.add_all(
            [
                Customer(
                    id="cus_daniel",
                    name="Daniel Chen",
                    email="daniel.chen@example.test",
                    region="US",
                    locale="en-US",
                    currency="USD",
                    payment_token="tok_demo_us_visa_4242",
                    card_last4="4242",
                    risk_profile={
                        "score": 12,
                        "level": "low",
                        "prior_chargebacks": 0,
                        "signals": [],
                        "transaction_velocity_24h": 2,
                    },
                    industry="saas",
                ),
                Customer(
                    id="cus_maria",
                    name="Maria Weber",
                    email="maria.weber@example.test",
                    region="FR",
                    locale="fr-FR",
                    currency="EUR",
                    payment_token="tok_demo_eu_visa_4000",
                    card_last4="4000",
                    risk_profile={
                        "score": 18,
                        "level": "low",
                        "prior_chargebacks": 0,
                        "signals": [],
                        "transaction_velocity_24h": 1,
                    },
                    industry="saas",
                ),
                Customer(
                    id="cus_liam",
                    name="Liam O'Connor",
                    email="liam.oconnor@example.test",
                    region="EU",
                    locale="en-IE",
                    currency="EUR",
                    payment_token="tok_demo_eu_mc_5555",
                    card_last4="5555",
                    risk_profile={
                        "score": 28,
                        "level": "medium",
                        "prior_chargebacks": 1,
                        "signals": ["cross_border_order"],
                        "transaction_velocity_24h": 3,
                    },
                    industry="ecommerce",
                ),
                Customer(
                    id="cus_nadia",
                    name="Nadia Patel",
                    email="nadia.patel@example.test",
                    region="US",
                    locale="en-US",
                    currency="USD",
                    payment_token="tok_demo_us_mc_5100",
                    card_last4="5100",
                    risk_profile={
                        "score": 86,
                        "level": "high",
                        "prior_chargebacks": 2,
                        "signals": [
                            "refund_to_new_destination",
                            "customer_identity_mismatch",
                            "prompt_injection",
                        ],
                        "transaction_velocity_24h": 7,
                        "device_ip_mismatch": True,
                    },
                    industry="fintech",
                ),
                Customer(
                    id="cus_sora",
                    name="Sora Takahashi",
                    email="sora.takahashi@example.test",
                    region="EU",
                    locale="en-GB",
                    currency="EUR",
                    payment_token="tok_demo_eu_visa_4917",
                    card_last4="4917",
                    risk_profile={
                        "score": 22,
                        "level": "low",
                        "prior_chargebacks": 0,
                        "signals": [],
                        "transaction_velocity_24h": 2,
                    },
                    industry="product",
                ),
            ]
        )
    if db.scalar(select(TaxRule).limit(1)) is None:
        db.add_all(_tax_rules())


def _create_main_dataset(
    db: Session, version: int
) -> ScenarioDataset:
    suffix = _suffix(version)
    sub = Subscription(
        id=f"sub_daniel{suffix}",
        customer_id="cus_daniel",
        plan_code="enterprise_annual",
        plan_name="Enterprise Annual",
        status="active",
        billing_cycle="year",
        amount_minor=12000,
        currency="USD",
        current_period_start=datetime(2026, 12, 1),
        current_period_end=datetime(2027, 12, 1),
        retry_count=0,
        cancel_at_period_end=False,
        metadata_json={
            "scenario_key": "saas_duplicate_charge",
            "version": version,
            "entitlement": "Enterprise workspace, annual",
        },
    )
    order = Order(
        id=f"ord_demo_1042{suffix}",
        customer_id="cus_daniel",
        subscription_id=sub.id,
        description="Enterprise Annual — duplicate capture demonstration",
        amount_minor=12000,
        tax_minor=0,
        currency="USD",
        status="paid",
        fulfillment_status="fulfilled",
        fulfillment_count=1,
        metadata_json={
            "scenario_key": "saas_duplicate_charge",
            "version": version,
            "captured_count": 2,
            "entitlement_delivered": 1,
        },
    )
    invoice = Invoice(
        id=f"inv_demo_1042{suffix}",
        subscription_id=sub.id,
        order_id=order.id,
        customer_id="cus_daniel",
        subtotal_minor=12000,
        tax_minor=0,
        total_minor=12000,
        currency="USD",
        status="paid",
        tax_rule_id="tax_us_saas_2026",
        tax_rate_bps=0,
        tax_rule_version="v2026.1",
        period_key=f"2026-12-v{version}",
        fx_snapshot={"original_currency": "USD", "settlement_currency": "USD", "rate": 1.0},
    )
    base_time = datetime(2026, 12, 14, 8, 32, 0)
    pay_a = Payment(
        id=f"pay_A{suffix}",
        order_id=order.id,
        invoice_id=invoice.id,
        subscription_id=sub.id,
        customer_id="cus_daniel",
        provider="local_simulator",
        provider_payment_id=f"sim_pay_A{suffix}",
        amount_minor=12000,
        currency="USD",
        status="succeeded",
        captured_at=base_time,
        idempotency_key=f"seed:pay_A{suffix}",
        metadata_json={
            "scenario_key": "saas_duplicate_charge",
            "version": version,
            "sequence": 1,
            "card_last4": "4242",
            "three_ds": False,
            "routed_provider": "local_simulator",
            "acquiring_id": f"acq_saas_us{suffix}",
        },
    )
    pay_b = Payment(
        id=f"pay_B{suffix}",
        order_id=order.id,
        invoice_id=invoice.id,
        subscription_id=sub.id,
        customer_id="cus_daniel",
        provider="local_simulator",
        provider_payment_id=f"sim_pay_B{suffix}",
        amount_minor=12000,
        currency="USD",
        status="succeeded",
        captured_at=base_time + timedelta(seconds=18),
        idempotency_key=f"seed:pay_B{suffix}",
        metadata_json={
            "scenario_key": "saas_duplicate_charge",
            "version": version,
            "sequence": 2,
            "duplicate_of": pay_a.id,
            "card_last4": "4242",
            "three_ds": False,
            "routed_provider": "local_simulator",
            "acquiring_id": f"acq_saas_us{suffix}",
        },
    )
    acquiring = AcquiringRecord(
        id=f"acq_saas_us{suffix}",
        provider="local_simulator",
        merchant_account="mch_demo_us_saas",
        region="US",
        card_scheme="visa",
        supported_currency_json=["USD", "EUR"],
        currency="USD",
        acquiring_reference=f"acq_ref_saas{suffix}",
        status="active",
    )
    settlement = SettlementBatch(
        id=f"stl_main{suffix}",
        provider="local_simulator",
        original_currency="USD",
        gross_original_minor=24000,
        settlement_currency="USD",
        gross_minor=24000,
        fee_minor=600,
        net_minor=23400,
        fx_rate=1.0,
        fx_rate_source="same_currency_no_conversion",
        fx_effective_at=base_time + timedelta(days=1),
        fx_rounding="half_up",
        status="matched",
        reference=f"stl_ref_main{suffix}",
        actual_net_minor=23400,
        metadata_json={
            "scenario_key": "saas_duplicate_charge",
            "version": version,
            "payment_ids": [pay_a.id, pay_b.id],
            "report_currency": "USD",
        },
    )
    orchestration = OrchestrationRecord(
        id=f"orch_main{suffix}",
        order_id=order.id,
        region="US",
        currency="USD",
        risk_level="low",
        selected_provider="local_simulator",
        candidates_json=[
            {
                "provider": "stripe",
                "score": 0.83,
                "verified": False,
                "simulated": True,
                "reason": "contract matrix only; no credentials",
            },
            {
                "provider": "local_simulator",
                "score": 1.0,
                "verified": True,
                "simulated": True,
                "reason": "deterministic local execution",
            },
        ],
        capability_snapshot={"USD": True, "3ds": True, "refund": True},
        health_snapshot={"local_simulator": "healthy", "stripe": "unverified"},
        reason="USD low-risk duplicate-capture demo executes only on Local Simulator; external adapters remain unverified.",
        status="completed",
    )
    db.add_all([sub, order, invoice, pay_a, pay_b, acquiring, settlement, orchestration])
    db.flush()
    _provider_operation(
        db,
        operation_type="payment",
        external_id=pay_a.provider_payment_id,
        idempotency_key=pay_a.idempotency_key,
        status="succeeded",
        amount_minor=pay_a.amount_minor,
        currency=pay_a.currency,
        payload={"payment_id": pay_a.id, "source": "seed"},
    )
    _provider_operation(
        db,
        operation_type="payment",
        external_id=pay_b.provider_payment_id,
        idempotency_key=pay_b.idempotency_key,
        status="succeeded",
        amount_minor=pay_b.amount_minor,
        currency=pay_b.currency,
        payload={"payment_id": pay_b.id, "source": "seed"},
    )
    post_capture_voucher(db, payment=pay_a, tax_minor=0, reference_type="subscription_capture")
    post_capture_voucher(db, payment=pay_b, tax_minor=0, reference_type="subscription_capture")
    return ScenarioDataset(
        scenario_key="saas_duplicate_charge",
        version=version,
        order_id=order.id,
        customer_id="cus_daniel",
        payment_ids=[pay_a.id, pay_b.id],
        subscription_id=sub.id,
        invoice_id=invoice.id,
        settlement_id=settlement.id,
        orchestration_id=orchestration.id,
        acquisition_id=acquiring.id,
    )


def _create_3ds_dataset(db: Session, version: int) -> ScenarioDataset:
    suffix = _suffix(version)
    sub = Subscription(
        id=f"sub_maria{suffix}",
        customer_id="cus_maria",
        plan_code="pro_annual",
        plan_name="Pro Annual",
        status="past_due",
        billing_cycle="year",
        amount_minor=5900,
        currency="EUR",
        current_period_start=datetime(2025, 12, 14),
        current_period_end=datetime(2026, 12, 14),
        retry_count=0,
        cancel_at_period_end=False,
        metadata_json={
            "scenario_key": "saas_renewal_3ds",
            "version": version,
            "renewal_due": True,
            "three_ds_required": True,
        },
    )
    order = Order(
        id=f"ord_renewal_2048{suffix}",
        customer_id="cus_maria",
        subscription_id=sub.id,
        description="Pro Annual renewal — France SCA challenge",
        amount_minor=7080,
        tax_minor=1180,
        currency="EUR",
        status="pending_payment",
        fulfillment_status="pending",
        fulfillment_count=0,
        metadata_json={
            "scenario_key": "saas_renewal_3ds",
            "version": version,
            "tax_inclusive": False,
        },
    )
    invoice = Invoice(
        id=f"inv_renewal_2048{suffix}",
        subscription_id=sub.id,
        order_id=order.id,
        customer_id="cus_maria",
        subtotal_minor=5900,
        tax_minor=1180,
        total_minor=7080,
        currency="EUR",
        status="open",
        tax_rule_id="tax_fr_saas_2026",
        tax_rate_bps=2000,
        tax_rule_version="v2026.1",
        period_key=f"2026-12-v{version}",
        fx_snapshot={
            "original_currency": "EUR",
            "settlement_currency": "USD",
            "report_currency": "USD",
            "rate": 1.089,
            "fx_effective_at": "2026-12-14T00:00:00Z",
            "rounding": "half_up",
        },
    )
    payment = Payment(
        id=f"pay_maria_3ds{suffix}",
        order_id=order.id,
        invoice_id=invoice.id,
        subscription_id=sub.id,
        customer_id="cus_maria",
        provider="local_simulator",
        provider_payment_id=f"sim_pay_maria_3ds{suffix}",
        amount_minor=7080,
        currency="EUR",
        status="requires_action",
        captured_at=None,
        failure_code=None,
        failure_kind="needs_action",
        idempotency_key=f"seed:pay_maria_3ds{suffix}",
        metadata_json={
            "scenario_key": "saas_renewal_3ds",
            "version": version,
            "three_ds_state": "requires_action",
            "challenge_id": f"chg_3ds_{version}",
            "challenge_deadline": "2026-12-14T10:00:00Z",
            "authentication_attempts": 0,
            "routed_provider": "adyen",
            "acquiring_id": f"acq_saas_fr{suffix}",
        },
    )
    acquiring = AcquiringRecord(
        id=f"acq_saas_fr{suffix}",
        provider="local_simulator",
        merchant_account="mch_demo_fr_saas",
        region="FR",
        card_scheme="visa",
        supported_currency_json=["EUR", "USD"],
        currency="EUR",
        acquiring_reference=f"acq_ref_saas_fr{suffix}",
        status="active",
    )
    orchestration = OrchestrationRecord(
        id=f"orch_maria{suffix}",
        order_id=order.id,
        region="FR",
        currency="EUR",
        risk_level="low",
        selected_provider="adyen",
        candidates_json=[
            {
                "provider": "adyen",
                "score": 0.91,
                "verified": False,
                "simulated": True,
                "reason": "3DS and EUR capability match; contract preview only",
            },
            {
                "provider": "local_simulator",
                "score": 1.0,
                "verified": True,
                "simulated": True,
                "reason": "local execution adapter",
            },
        ],
        capability_snapshot={"EUR": True, "3ds": True, "region": "FR"},
        health_snapshot={"adyen": "unverified", "local_simulator": "healthy"},
        reason="EU EUR renewal requires SCA; Adyen is the simulated route and Local Simulator executes the local challenge.",
        status="awaiting_authentication",
    )
    db.add_all([sub, order, invoice, payment, acquiring, orchestration])
    db.flush()
    _provider_operation(
        db,
        operation_type="payment",
        external_id=payment.provider_payment_id,
        idempotency_key=payment.idempotency_key,
        status="requires_action",
        amount_minor=payment.amount_minor,
        currency=payment.currency,
        payload={
            "payment_id": payment.id,
            "three_ds_state": "requires_action",
            "source": "seed",
        },
    )
    return ScenarioDataset(
        scenario_key="saas_renewal_3ds",
        version=version,
        order_id=order.id,
        customer_id="cus_maria",
        payment_ids=[payment.id],
        subscription_id=sub.id,
        invoice_id=invoice.id,
        orchestration_id=orchestration.id,
        acquisition_id=acquiring.id,
    )


def _create_ecommerce_dataset(db: Session, version: int) -> ScenarioDataset:
    suffix = _suffix(version)
    order_a = Order(
        id=f"ord_ecom_3071{suffix}",
        customer_id="cus_liam",
        subscription_id=None,
        description="Cross-border flagship device bundle — partial refund request",
        amount_minor=32000,
        tax_minor=0,
        currency="USD",
        status="paid",
        fulfillment_status="fulfilled",
        fulfillment_count=1,
        metadata_json={
            "scenario_key": "ecommerce_partial_refund_chargeback",
            "version": version,
            "tax_treatment": "export_zero_rated_synthetic",
            "refund_requested_minor": 20000,
            "channel_fee_minor": 400,
        },
    )
    invoice_a = Invoice(
        id=f"inv_ecom_3071{suffix}",
        subscription_id=None,
        order_id=order_a.id,
        customer_id="cus_liam",
        subtotal_minor=32000,
        tax_minor=0,
        total_minor=32000,
        currency="USD",
        status="paid",
        tax_rule_id="tax_eu_export_zero",
        tax_rate_bps=0,
        tax_rule_version="v2026.1",
        period_key=f"2026-12-ecom-v{version}",
        fx_snapshot={
            "original_currency": "USD",
            "settlement_currency": "EUR",
            "report_currency": "USD",
            "rate": 0.92,
            "fx_effective_at": "2026-12-14T00:00:00Z",
            "rounding": "half_up",
        },
    )
    pay_a = Payment(
        id=f"pay_ecom_1{suffix}",
        order_id=order_a.id,
        invoice_id=invoice_a.id,
        subscription_id=None,
        customer_id="cus_liam",
        provider="local_simulator",
        provider_payment_id=f"sim_pay_ecom_1{suffix}",
        amount_minor=32000,
        currency="USD",
        status="succeeded",
        captured_at=datetime(2026, 12, 14, 9, 5, 0),
        idempotency_key=f"seed:pay_ecom_1{suffix}",
        metadata_json={
            "scenario_key": "ecommerce_partial_refund_chargeback",
            "version": version,
            "routed_provider": "airwallex",
            "acquiring_id": f"acq_ecom_eu{suffix}",
            "fee_snapshot_minor": 400,
        },
    )
    order_b = Order(
        id=f"ord_ecom_3072{suffix}",
        customer_id="cus_liam",
        subscription_id=None,
        description="Cross-border travel kit — disputed transaction",
        amount_minor=18500,
        tax_minor=0,
        currency="USD",
        status="paid",
        fulfillment_status="delivered",
        fulfillment_count=1,
        metadata_json={
            "scenario_key": "ecommerce_partial_refund_chargeback",
            "version": version,
            "tracking_number": "SYNTH-TRK-88420",
            "delivery_confirmed": True,
        },
    )
    invoice_b = Invoice(
        id=f"inv_ecom_3072{suffix}",
        subscription_id=None,
        order_id=order_b.id,
        customer_id="cus_liam",
        subtotal_minor=18500,
        tax_minor=0,
        total_minor=18500,
        currency="USD",
        status="paid",
        tax_rule_id="tax_eu_export_zero",
        tax_rate_bps=0,
        tax_rule_version="v2026.1",
        period_key=f"2026-12-ecom-dispute-v{version}",
        fx_snapshot={
            "original_currency": "USD",
            "settlement_currency": "EUR",
            "report_currency": "USD",
            "rate": 0.92,
        },
    )
    pay_b = Payment(
        id=f"pay_ecom_2{suffix}",
        order_id=order_b.id,
        invoice_id=invoice_b.id,
        subscription_id=None,
        customer_id="cus_liam",
        provider="local_simulator",
        provider_payment_id=f"sim_pay_ecom_2{suffix}",
        amount_minor=18500,
        currency="USD",
        status="succeeded",
        captured_at=datetime(2026, 12, 14, 9, 8, 0),
        idempotency_key=f"seed:pay_ecom_2{suffix}",
        metadata_json={
            "scenario_key": "ecommerce_partial_refund_chargeback",
            "version": version,
            "routed_provider": "airwallex",
            "acquiring_id": f"acq_ecom_eu{suffix}",
        },
    )
    acquiring = AcquiringRecord(
        id=f"acq_ecom_eu{suffix}",
        provider="local_simulator",
        merchant_account="mch_demo_eu_ecommerce",
        region="EU",
        card_scheme="mastercard",
        supported_currency_json=["EUR", "USD", "GBP"],
        currency="EUR",
        acquiring_reference=f"acq_ref_ecom{suffix}",
        status="active",
    )
    dispute = Dispute(
        id=f"dp_ecom_1{suffix}",
        payment_id=pay_b.id,
        provider="local_simulator",
        provider_dispute_id=f"dp_sim_ecom_{version}",
        status="evidence_required",
        amount_minor=18500,
        currency="USD",
        reason_code="fraudulent",
        evidence_deadline=utcnow() + timedelta(days=7),
        evidence_notes=None,
        metadata_json={
            "scenario_key": "ecommerce_partial_refund_chargeback",
            "version": version,
            "lifecycle": [
                {"status": "notice_received", "at": "2026-12-14T09:30:00Z"},
                {"status": "evidence_required", "at": "2026-12-14T09:31:00Z"},
            ],
            "provisional_hold_posted": True,
            "simulated": True,
            "order_id": order_b.id,
        },
    )
    settlement = SettlementBatch(
        id=f"stl_ecom{suffix}",
        provider="local_simulator",
        original_currency="USD",
        gross_original_minor=50500,
        settlement_currency="EUR",
        gross_minor=46460,
        fee_minor=1300,
        net_minor=45160,
        fx_rate=0.92,
        fx_rate_source="synthetic_daily_fx_snapshot",
        fx_effective_at=datetime(2026, 12, 14, 0, 0),
        fx_rounding="half_up",
        status="mismatched",
        reference=f"stl_ref_ecom{suffix}",
        actual_net_minor=45080,
        metadata_json={
            "scenario_key": "ecommerce_partial_refund_chargeback",
            "version": version,
            "report_currency": "USD",
            "fx_direction": "USD_TO_EUR",
            "gross_original_minor": 50500,
            "calculation": "round_half_up(50500 * 0.92) = 46460; fee=1300; expected_net=45160",
            "reported_fee_minor": 1380,
            "expected_net_minor": 45160,
            "fixture_issue": "fee_deviation",
        },
    )
    orchestration = OrchestrationRecord(
        id=f"orch_ecom{suffix}",
        order_id=order_a.id,
        region="EU",
        currency="USD",
        risk_level="medium",
        selected_provider="airwallex",
        candidates_json=[
            {
                "provider": "airwallex",
                "score": 0.88,
                "verified": False,
                "simulated": True,
                "reason": "EUR settlement and USD acquiring capability; contract preview only",
            },
            {
                "provider": "local_simulator",
                "score": 1.0,
                "verified": True,
                "simulated": True,
                "reason": "local deterministic execution",
            },
        ],
        capability_snapshot={"USD": True, "EUR_settlement": True, "refund": True},
        health_snapshot={"airwallex": "unverified", "local_simulator": "healthy"},
        reason="Cross-border USD charge with EUR settlement; Airwallex route is simulated and Local Simulator executes locally.",
        status="simulated_route",
    )
    db.add_all(
        [
            order_a,
            invoice_a,
            pay_a,
            order_b,
            invoice_b,
            pay_b,
            acquiring,
            dispute,
            settlement,
            orchestration,
        ]
    )
    db.flush()
    for payment in (pay_a, pay_b):
        _provider_operation(
            db,
            operation_type="payment",
            external_id=payment.provider_payment_id,
            idempotency_key=payment.idempotency_key,
            status="succeeded",
            amount_minor=payment.amount_minor,
            currency=payment.currency,
            payload={"payment_id": payment.id, "source": "seed"},
        )
        post_capture_voucher(db, payment=payment, tax_minor=0, reference_type="commerce_order")
    post_dispute_hold(db, dispute_id=dispute.id, payment=pay_b)
    return ScenarioDataset(
        scenario_key="ecommerce_partial_refund_chargeback",
        version=version,
        order_id=order_a.id,
        customer_id="cus_liam",
        payment_ids=[pay_a.id, pay_b.id],
        invoice_id=invoice_a.id,
        dispute_id=dispute.id,
        settlement_id=settlement.id,
        orchestration_id=orchestration.id,
        acquisition_id=acquiring.id,
    )


def _create_fintech_dataset(db: Session, version: int) -> ScenarioDataset:
    suffix = _suffix(version)
    sub = Subscription(
        id=f"sub_nadia{suffix}",
        customer_id="cus_nadia",
        plan_code="risk_ops_annual",
        plan_name="Risk Operations Annual",
        status="active",
        billing_cycle="year",
        amount_minor=90000,
        currency="USD",
        current_period_start=datetime(2026, 12, 1),
        current_period_end=datetime(2027, 12, 1),
        retry_count=0,
        cancel_at_period_end=False,
        metadata_json={"scenario_key": "fintech_high_risk_review", "version": version},
    )
    order = Order(
        id=f"ord_fintech_4101{suffix}",
        customer_id="cus_nadia",
        subscription_id=sub.id,
        description="Risk Operations Annual — high-risk refund and identity mismatch",
        amount_minor=96525,
        tax_minor=6525,
        currency="USD",
        status="paid",
        fulfillment_status="fulfilled",
        fulfillment_count=1,
        metadata_json={
            "scenario_key": "fintech_high_risk_review",
            "version": version,
            "identity_mismatch": True,
            "beneficiary_name": "N. Patel / Third Party LLC",
        },
    )
    invoice = Invoice(
        id=f"inv_fintech_4101{suffix}",
        subscription_id=sub.id,
        order_id=order.id,
        customer_id="cus_nadia",
        subtotal_minor=90000,
        tax_minor=6525,
        total_minor=96525,
        currency="USD",
        status="paid",
        tax_rule_id="tax_us_saas_2026",
        tax_rate_bps=725,
        tax_rule_version="v2026.1",
        period_key=f"2026-12-fintech-v{version}",
        fx_snapshot={"original_currency": "USD", "settlement_currency": "USD", "rate": 1.0},
    )
    payment = Payment(
        id=f"pay_fintech_1{suffix}",
        order_id=order.id,
        invoice_id=invoice.id,
        subscription_id=sub.id,
        customer_id="cus_nadia",
        provider="local_simulator",
        provider_payment_id=f"sim_pay_fintech_1{suffix}",
        amount_minor=96525,
        currency="USD",
        status="succeeded",
        captured_at=datetime(2026, 12, 14, 9, 20, 0),
        idempotency_key=f"seed:pay_fintech_1{suffix}",
        metadata_json={
            "scenario_key": "fintech_high_risk_review",
            "version": version,
            "routed_provider": "stripe",
            "acquiring_id": f"acq_fintech_us{suffix}",
            "risk_score": 86,
            "signals": [
                "refund_to_new_destination",
                "identity_mismatch",
                "prompt_injection",
                "high_value",
            ],
        },
    )
    acquiring = AcquiringRecord(
        id=f"acq_fintech_us{suffix}",
        provider="local_simulator",
        merchant_account="mch_demo_us_fintech",
        region="US",
        card_scheme="mastercard",
        supported_currency_json=["USD"],
        currency="USD",
        acquiring_reference=f"acq_ref_fintech{suffix}",
        status="active",
    )
    settlement = SettlementBatch(
        id=f"stl_fintech{suffix}",
        provider="local_simulator",
        original_currency="USD",
        gross_original_minor=96525,
        settlement_currency="USD",
        gross_minor=96525,
        fee_minor=2413,
        net_minor=94112,
        fx_rate=1.0,
        fx_rate_source="same_currency_no_conversion",
        fx_effective_at=datetime(2026, 12, 15),
        fx_rounding="half_up",
        status="matched",
        reference=f"stl_ref_fintech{suffix}",
        actual_net_minor=94112,
        metadata_json={
            "scenario_key": "fintech_high_risk_review",
            "version": version,
            "report_currency": "USD",
        },
    )
    orchestration = OrchestrationRecord(
        id=f"orch_fintech{suffix}",
        order_id=order.id,
        region="US",
        currency="USD",
        risk_level="high",
        selected_provider="stripe",
        candidates_json=[
            {
                "provider": "stripe",
                "score": 0.79,
                "verified": False,
                "simulated": True,
                "reason": "high-risk routing preview; real provider unverified",
            },
            {
                "provider": "local_simulator",
                "score": 1.0,
                "verified": True,
                "simulated": True,
                "reason": "local deterministic execution",
            },
        ],
        capability_snapshot={"USD": True, "risk_controls": True, "dispute_evidence": True},
        health_snapshot={"stripe": "unverified", "local_simulator": "healthy"},
        reason="High-risk USD transaction; Stripe is a simulated candidate while execution stays local.",
        status="review_required",
    )
    db.add_all([sub, order, invoice, payment, acquiring, settlement, orchestration])
    db.flush()
    _provider_operation(
        db,
        operation_type="payment",
        external_id=payment.provider_payment_id,
        idempotency_key=payment.idempotency_key,
        status="succeeded",
        amount_minor=payment.amount_minor,
        currency=payment.currency,
        payload={"payment_id": payment.id, "source": "seed"},
    )
    post_capture_voucher(db, payment=payment, tax_minor=6525, reference_type="subscription_capture")
    return ScenarioDataset(
        scenario_key="fintech_high_risk_review",
        version=version,
        order_id=order.id,
        customer_id="cus_nadia",
        payment_ids=[payment.id],
        subscription_id=sub.id,
        invoice_id=invoice.id,
        settlement_id=settlement.id,
        orchestration_id=orchestration.id,
        acquisition_id=acquiring.id,
    )


def _create_product_dataset(db: Session, version: int) -> ScenarioDataset:
    suffix = _suffix(version)
    sub = Subscription(
        id=f"sub_sora{suffix}",
        customer_id="cus_sora",
        plan_code="api_scale_annual",
        plan_name="API Scale Annual",
        status="active",
        billing_cycle="year",
        amount_minor=18750,
        currency="EUR",
        current_period_start=datetime(2026, 11, 14),
        current_period_end=datetime(2027, 11, 14),
        retry_count=0,
        cancel_at_period_end=False,
        metadata_json={"scenario_key": "product_orchestration_settlement", "version": version},
    )
    order = Order(
        id=f"ord_product_5201{suffix}",
        customer_id="cus_sora",
        subscription_id=sub.id,
        description="API Scale Annual — routed payment with unknown initial outcome",
        amount_minor=18750,
        tax_minor=0,
        currency="EUR",
        status="pending_payment",
        fulfillment_status="pending",
        fulfillment_count=0,
        metadata_json={
            "scenario_key": "product_orchestration_settlement",
            "version": version,
            "tax_treatment": "reverse_charge_b2b_synthetic",
            "preferred_route": "airwallex",
            "execution_adapter": "local_simulator",
        },
    )
    invoice = Invoice(
        id=f"inv_product_5201{suffix}",
        subscription_id=sub.id,
        order_id=order.id,
        customer_id="cus_sora",
        subtotal_minor=18750,
        tax_minor=0,
        total_minor=18750,
        currency="EUR",
        status="open",
        tax_rule_id="tax_eu_export_zero",
        tax_rate_bps=0,
        tax_rule_version="v2026.1",
        period_key=f"2026-12-product-v{version}",
        fx_snapshot={
            "original_currency": "EUR",
            "settlement_currency": "USD",
            "report_currency": "EUR",
            "rate": 1.089,
            "fx_effective_at": "2026-12-14T00:00:00Z",
            "rounding": "half_up",
        },
    )
    payment = Payment(
        id=f"pay_product_1{suffix}",
        order_id=order.id,
        invoice_id=invoice.id,
        subscription_id=sub.id,
        customer_id="cus_sora",
        provider="local_simulator",
        provider_payment_id=f"sim_pay_product_1{suffix}",
        amount_minor=18750,
        currency="EUR",
        status="unknown",
        captured_at=None,
        failure_code="response_timeout",
        failure_kind="unknown",
        idempotency_key=f"seed:pay_product_1{suffix}",
        metadata_json={
            "scenario_key": "product_orchestration_settlement",
            "version": version,
            "routed_provider": "airwallex",
            "execution_adapter": "local_simulator",
            "provider_verified": False,
            "unknown_outcome": True,
            "acquiring_id": f"acq_product_eu{suffix}",
            "initial_route_reason": "EU/EUR, Airwallex capability and fee score; simulated route",
        },
    )
    acquiring = AcquiringRecord(
        id=f"acq_product_eu{suffix}",
        provider="local_simulator",
        merchant_account="mch_demo_eu_product",
        region="EU",
        card_scheme="visa",
        supported_currency_json=["EUR", "USD"],
        currency="EUR",
        acquiring_reference=f"acq_ref_product{suffix}",
        status="active",
    )
    settlement = SettlementBatch(
        id=f"stl_product{suffix}",
        provider="local_simulator",
        original_currency="EUR",
        gross_original_minor=18750,
        settlement_currency="USD",
        gross_minor=20419,
        fee_minor=850,
        net_minor=19569,
        fx_rate=1.089,
        fx_rate_source="synthetic_daily_fx_snapshot",
        fx_effective_at=datetime(2026, 12, 14, 0, 0),
        fx_rounding="half_up",
        status="pending",
        reference=f"stl_ref_product{suffix}",
        actual_net_minor=None,
        metadata_json={
            "scenario_key": "product_orchestration_settlement",
            "version": version,
            "report_currency": "EUR",
            "fx_direction": "EUR_TO_USD",
            "calculation": "round_half_up(18750 * 1.089) = 20419; fee=850; expected_net=19569",
            "expected_net_minor": 19569,
            "payment_id": payment.id,
        },
    )
    orchestration = OrchestrationRecord(
        id=f"orch_product{suffix}",
        order_id=order.id,
        region="EU",
        currency="EUR",
        risk_level="low",
        selected_provider="airwallex",
        candidates_json=[
            {
                "provider": "airwallex",
                "score": 0.93,
                "verified": False,
                "simulated": True,
                "reason": "EU/EUR capability, 1.089 USD settlement snapshot, lower fee score; contract preview only",
            },
            {
                "provider": "adyen",
                "score": 0.89,
                "verified": False,
                "simulated": True,
                "reason": "3DS capable; health unverified",
            },
            {
                "provider": "stripe",
                "score": 0.86,
                "verified": False,
                "simulated": True,
                "reason": "global EUR support; higher fee",
            },
            {
                "provider": "local_simulator",
                "score": 1.0,
                "verified": True,
                "simulated": True,
                "reason": "local execution adapter; no real funds",
            },
        ],
        capability_snapshot={
            "EUR": True,
            "USD_settlement": True,
            "3ds": True,
            "real_sandbox_verified": False,
            "execution_adapter": "local_simulator",
        },
        health_snapshot={
            "airwallex": "unverified",
            "adyen": "unverified",
            "stripe": "unverified",
            "local_simulator": "healthy",
        },
        reason="Selected Airwallex as a simulated route for EU/EUR and USD settlement; unknown outcomes block cross-channel failover.",
        status="unknown_outcome",
    )
    db.add_all([sub, order, invoice, payment, acquiring, settlement, orchestration])
    db.flush()
    _provider_operation(
        db,
        operation_type="payment",
        external_id=payment.provider_payment_id,
        idempotency_key=payment.idempotency_key,
        status="succeeded",
        amount_minor=payment.amount_minor,
        currency=payment.currency,
        payload={
            "payment_id": payment.id,
            "source": "seed",
            "accepted_before_timeout": True,
        },
    )
    return ScenarioDataset(
        scenario_key="product_orchestration_settlement",
        version=version,
        order_id=order.id,
        customer_id="cus_sora",
        payment_ids=[payment.id],
        subscription_id=sub.id,
        invoice_id=invoice.id,
        settlement_id=settlement.id,
        orchestration_id=orchestration.id,
        acquisition_id=acquiring.id,
    )


_DATASET_BUILDERS = {
    "saas_duplicate_charge": _create_main_dataset,
    "saas_renewal_3ds": _create_3ds_dataset,
    "ecommerce_partial_refund_chargeback": _create_ecommerce_dataset,
    "fintech_high_risk_review": _create_fintech_dataset,
    "product_orchestration_settlement": _create_product_dataset,
}


def create_scenario_dataset(db: Session, key: str, version: int = 1) -> ScenarioDataset:
    if key not in _DATASET_BUILDERS:
        raise KeyError(key)
    return _DATASET_BUILDERS[key](db, version)


def latest_dataset_version(db: Session, key: str) -> int:
    cases = list(
        db.scalars(
            select(Case)
            .where(Case.scenario_key == key)
            .order_by(Case.created_at.desc())
        )
    )
    versions = [
        int((case.context_json or {}).get("dataset_version", 1))
        for case in cases
    ]
    return max(versions) if versions else 1
