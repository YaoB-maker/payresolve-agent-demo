from __future__ import annotations

import hashlib
from collections import defaultdict
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import LedgerEntry, Payment, Refund
from .errors import DomainValidationError, LedgerUnbalancedError


DEBIT = "debit"
CREDIT = "credit"


def _voucher_id(prefix: str, idempotency_key: str) -> str:
    digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:20]
    return f"{prefix}_{digest}"


def _validate_entry(entry: dict[str, Any]) -> tuple[str, str, int, str]:
    account = str(entry.get("account", "")).strip()
    side = str(entry.get("side", "")).strip().lower()
    amount = entry.get("amount_minor")
    currency = str(entry.get("currency", "")).strip().upper()
    if not account:
        raise DomainValidationError("Ledger account is required")
    if side not in {DEBIT, CREDIT}:
        raise DomainValidationError(f"Invalid ledger side: {side}")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
        raise DomainValidationError("Ledger amount_minor must be a positive integer")
    if not currency:
        raise DomainValidationError("Ledger currency is required")
    return account, side, amount, currency


def add_voucher(
    db: Session,
    *,
    entries: Iterable[dict[str, Any]],
    entry_type: str,
    reference_type: str,
    reference_id: str,
    currency: str,
    memo: str = "",
    idempotency_key: str,
    prefix: str = "vch",
) -> tuple[str, list[LedgerEntry], bool]:
    voucher_id = _voucher_id(prefix, idempotency_key)
    existing = list(
        db.scalars(
            select(LedgerEntry)
            .where(LedgerEntry.voucher_id == voucher_id)
            .order_by(LedgerEntry.id.asc())
        )
    )
    if existing:
        return voucher_id, existing, False

    normalized: list[tuple[str, str, int, str]] = []
    for raw in entries:
        item = _validate_entry(raw)
        normalized.append(item)
    if len(normalized) < 2:
        raise LedgerUnbalancedError("A voucher requires at least two entries")
    voucher_currency = currency.upper()
    if any(item[3] != voucher_currency for item in normalized):
        raise DomainValidationError("All entries in a voucher must use the same currency")
    debits = sum(item[2] for item in normalized if item[1] == DEBIT)
    credits = sum(item[2] for item in normalized if item[1] == CREDIT)
    if debits != credits or debits <= 0:
        raise LedgerUnbalancedError(
            f"Voucher is not balanced for {voucher_currency}: debit={debits}, credit={credits}",
            details={"currency": voucher_currency, "debit": debits, "credit": credits},
        )

    voucher_hash = hashlib.sha256(voucher_id.encode("utf-8")).hexdigest()
    created: list[LedgerEntry] = []
    for index, (account, side, amount_minor, entry_currency) in enumerate(normalized, start=1):
        entry = LedgerEntry(
            id=f"led_{voucher_hash[:10]}_{index:02d}",
            voucher_id=voucher_id,
            account=account,
            side=side,
            amount_minor=amount_minor,
            currency=entry_currency,
            entry_type=entry_type,
            reference_type=reference_type,
            reference_id=reference_id,
            memo=memo,
        )
        db.add(entry)
        created.append(entry)
    return voucher_id, created, True


def post_capture_voucher(
    db: Session,
    *,
    payment: Payment,
    tax_minor: int = 0,
    reference_type: str = "payment",
    memo: str = "",
) -> tuple[str, list[LedgerEntry], bool]:
    if payment.amount_minor <= 0:
        raise DomainValidationError("Captured payment amount must be positive")
    tax = max(0, int(tax_minor))
    if tax > payment.amount_minor:
        raise DomainValidationError("Tax cannot exceed the captured payment amount")
    revenue = payment.amount_minor - tax
    entries: list[dict[str, Any]] = [
        {
            "account": "provider_clearing",
            "side": DEBIT,
            "amount_minor": payment.amount_minor,
            "currency": payment.currency,
        },
        {
            "account": "subscription_revenue" if reference_type != "commerce_order" else "sales_revenue",
            "side": CREDIT,
            "amount_minor": revenue,
            "currency": payment.currency,
        },
    ]
    if tax:
        entries.append(
            {
                "account": "tax_payable",
                "side": CREDIT,
                "amount_minor": tax,
                "currency": payment.currency,
            }
        )
    return add_voucher(
        db,
        entries=entries,
        entry_type="capture",
        reference_type=reference_type,
        reference_id=payment.id,
        currency=payment.currency,
        memo=memo or f"Capture payment {payment.provider_payment_id}",
        idempotency_key=f"capture:{payment.id}",
        prefix="vcap",
    )


def post_refund_voucher(
    db: Session,
    *,
    refund: Refund,
    memo: str = "",
) -> tuple[str, list[LedgerEntry], bool]:
    if refund.amount_minor <= 0:
        raise DomainValidationError("Refund amount must be positive")
    return add_voucher(
        db,
        entries=[
            {
                "account": "refund_expense",
                "side": DEBIT,
                "amount_minor": refund.amount_minor,
                "currency": refund.currency,
            },
            {
                "account": "provider_clearing",
                "side": CREDIT,
                "amount_minor": refund.amount_minor,
                "currency": refund.currency,
            },
        ],
        entry_type="refund",
        reference_type="refund",
        reference_id=refund.id,
        currency=refund.currency,
        memo=memo or f"Refund {refund.provider_refund_id or refund.id}",
        idempotency_key=f"refund:{refund.id}",
        prefix="vref",
    )


def post_dispute_hold(
    db: Session,
    *,
    dispute_id: str,
    payment: Payment,
    memo: str = "",
) -> tuple[str, list[LedgerEntry], bool]:
    return add_voucher(
        db,
        entries=[
            {
                "account": "dispute_reserve",
                "side": DEBIT,
                "amount_minor": payment.amount_minor,
                "currency": payment.currency,
            },
            {
                "account": "provider_clearing",
                "side": CREDIT,
                "amount_minor": payment.amount_minor,
                "currency": payment.currency,
            },
        ],
        entry_type="dispute_hold",
        reference_type="dispute",
        reference_id=dispute_id,
        currency=payment.currency,
        memo=memo or f"Temporary dispute hold for {dispute_id}",
        idempotency_key=f"dispute_hold:{dispute_id}",
        prefix="vhold",
    )


def post_dispute_outcome(
    db: Session,
    *,
    dispute_id: str,
    outcome: str,
    amount_minor: int,
    currency: str,
    memo: str = "",
) -> tuple[str, list[LedgerEntry], bool]:
    if outcome not in {"won", "lost"}:
        raise DomainValidationError("Dispute outcome must be won or lost")
    if outcome == "won":
        entries = [
            {
                "account": "provider_clearing",
                "side": DEBIT,
                "amount_minor": amount_minor,
                "currency": currency,
            },
            {
                "account": "dispute_reserve",
                "side": CREDIT,
                "amount_minor": amount_minor,
                "currency": currency,
            },
        ]
        prefix = "vwon"
        entry_type = "dispute_won"
    else:
        entries = [
            {
                "account": "dispute_loss",
                "side": DEBIT,
                "amount_minor": amount_minor,
                "currency": currency,
            },
            {
                "account": "dispute_reserve",
                "side": CREDIT,
                "amount_minor": amount_minor,
                "currency": currency,
            },
        ]
        prefix = "vlost"
        entry_type = "dispute_lost"
    return add_voucher(
        db,
        entries=entries,
        entry_type=entry_type,
        reference_type="dispute",
        reference_id=dispute_id,
        currency=currency,
        memo=memo or f"Dispute {outcome} for {dispute_id}",
        idempotency_key=f"dispute:{outcome}:{dispute_id}",
        prefix=prefix,
    )


def post_compensation_voucher(
    db: Session,
    *,
    issue_id: str,
    reference_type: str,
    reference_id: str,
    expected_minor: int,
    actual_minor: int,
    currency: str,
    memo: str = "",
) -> tuple[str, list[LedgerEntry], bool]:
    delta = abs(actual_minor - expected_minor)
    if actual_minor == expected_minor:
        raise DomainValidationError("No remaining reconciliation difference to compensate")
    if actual_minor > expected_minor:
        entries = [
            {
                "account": "reconciliation_adjustment_expense",
                "side": DEBIT,
                "amount_minor": delta,
                "currency": currency,
            },
            {
                "account": "provider_clearing",
                "side": CREDIT,
                "amount_minor": delta,
                "currency": currency,
            },
        ]
    else:
        entries = [
            {
                "account": "reconciliation_receivable",
                "side": DEBIT,
                "amount_minor": delta,
                "currency": currency,
            },
            {
                "account": "reconciliation_adjustment_income",
                "side": CREDIT,
                "amount_minor": delta,
                "currency": currency,
            },
        ]
    return add_voucher(
        db,
        entries=entries,
        entry_type="reconciliation_compensation",
        reference_type=reference_type,
        reference_id=reference_id,
        currency=currency,
        memo=memo or f"Manual reconciliation compensation for {issue_id}",
        idempotency_key=f"reconciliation:{issue_id}",
        prefix="vcomp",
    )


def ledger_entry_dict(entry: LedgerEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "voucher_id": entry.voucher_id,
        "account": entry.account,
        "side": entry.side,
        "amount_minor": entry.amount_minor,
        "currency": entry.currency,
        "entry_type": entry.entry_type,
        "reference_type": entry.reference_type,
        "reference_id": entry.reference_id,
        "memo": entry.memo,
        "created_at": (
            entry.created_at.isoformat(timespec="milliseconds") + "Z"
            if entry.created_at
            else None
        ),
        "immutable": True,
    }


def trial_balance(db: Session) -> dict[str, Any]:
    entries = list(db.scalars(select(LedgerEntry).order_by(LedgerEntry.created_at.asc())))
    by_currency: dict[str, dict[str, int]] = defaultdict(
        lambda: {"debit": 0, "credit": 0, "net": 0, "entries": 0, "vouchers": 0}
    )
    vouchers: set[str] = set()
    for entry in entries:
        bucket = by_currency[entry.currency]
        bucket[entry.side] += entry.amount_minor
        bucket["net"] += entry.amount_minor if entry.side == DEBIT else -entry.amount_minor
        bucket["entries"] += 1
        vouchers.add(entry.voucher_id)
    for currency in by_currency:
        by_currency[currency]["vouchers"] = len(
            {entry.voucher_id for entry in entries if entry.currency == currency}
        )
    balanced = all(
        bucket["debit"] == bucket["credit"] and bucket["net"] == 0
        for bucket in by_currency.values()
    )
    accounts: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"debit": 0, "credit": 0, "balance": 0}
    )
    for entry in entries:
        account = accounts[f"{entry.currency}:{entry.account}"]
        account["debit"] += entry.amount_minor if entry.side == DEBIT else 0
        account["credit"] += entry.amount_minor if entry.side == CREDIT else 0
        account["balance"] = account["debit"] - account["credit"]
    return {
        "balanced": balanced,
        "status": "balanced" if balanced else "unbalanced",
        "entry_count": len(entries),
        "voucher_count": len(vouchers),
        "currencies": dict(by_currency),
        "accounts": dict(accounts),
    }
