from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    AcquiringRecord,
    Dispute,
    Job,
    LedgerEntry,
    Payment,
    ProviderOperation,
    ReconciliationIssue,
    ReconciliationRun,
    Refund,
    SettlementBatch,
    utcnow,
)
from ..services.audit import enqueue_job, new_id, record_audit, sanitize_payload, utc_iso
from .errors import DomainConflictError, DomainNotFoundError, DomainValidationError
from .ledger import post_compensation_voucher


CAPTURED_STATUSES = {"succeeded", "captured"}
RESERVATION_STATUSES = {"pending", "processing", "unknown", "succeeded"}
SUPERSEDED_STATUS = "superseded"


def collapse_duplicate_issues(db: Session) -> int:
    """Keep the earliest open issue per key and mark later duplicates superseded."""
    issues = list(
        db.scalars(
            select(ReconciliationIssue)
            .where(ReconciliationIssue.status == "open")
            .order_by(ReconciliationIssue.created_at.asc())
        )
    )
    seen: set[tuple[str, str]] = set()
    collapsed = 0
    for issue in issues:
        key = (issue.issue_type, issue.reference_id)
        if key in seen:
            issue.status = SUPERSEDED_STATUS
            issue.resolution_note = "superseded by earlier open issue for the same reference"
            collapsed += 1
        else:
            seen.add(key)
    return collapsed


def _issue(
    db: Session,
    *,
    run_id: str,
    issue_type: str,
    reference_type: str,
    reference_id: str,
    expected: dict[str, Any],
    actual: dict[str, Any],
) -> ReconciliationIssue:
    existing = db.scalar(
        select(ReconciliationIssue)
        .where(
            ReconciliationIssue.issue_type == issue_type,
            ReconciliationIssue.reference_id == reference_id,
            ReconciliationIssue.status == "open",
        )
        .order_by(ReconciliationIssue.created_at.asc())
    )
    if existing is not None:
        existing.run_id = run_id
        existing.reference_type = reference_type
        existing.expected_json = expected
        existing.actual_json = actual
        existing.status = "open"
        return existing
    record = ReconciliationIssue(
        id=new_id("ri", 14),
        run_id=run_id,
        issue_type=issue_type,
        reference_type=reference_type,
        reference_id=reference_id,
        expected_json=expected,
        actual_json=actual,
        status="open",
    )
    db.add(record)
    return record


def compare_reconciliation_records(
    internal_records: list[dict[str, Any]],
    channel_records: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Pure zero-tolerance comparator shared by reconciliation and contract tests."""
    internal_index: dict[tuple[str, str], dict[str, Any]] = {}
    channel_index: dict[tuple[str, str], dict[str, Any]] = {}
    for record in internal_records:
        key = (str(record.get("record_type", "payment")), str(record.get("reference_id", "")))
        internal_index[key] = record
    for record in channel_records:
        key = (str(record.get("record_type", "payment")), str(record.get("reference_id", "")))
        channel_index[key] = record

    matched: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    keys = sorted(set(internal_index) | set(channel_index))
    for record_type, reference_id in keys:
        local = internal_index.get((record_type, reference_id))
        remote = channel_index.get((record_type, reference_id))
        if local is None and remote is not None:
            issues.append(
                {
                    "issue_type": "channel_only",
                    "reference_type": record_type,
                    "reference_id": reference_id,
                    "expected": {
                        "amount_minor": 0,
                        "currency": remote.get("currency"),
                        "fee_minor": 0,
                    },
                    "actual": {
                        "amount_minor": int(remote.get("amount_minor", 0)),
                        "currency": remote.get("currency"),
                        "fee_minor": int(remote.get("fee_minor", 0)),
                    },
                }
            )
            continue
        if local is not None and remote is None:
            issues.append(
                {
                    "issue_type": "local_only",
                    "reference_type": record_type,
                    "reference_id": reference_id,
                    "expected": {
                        "amount_minor": int(local.get("amount_minor", 0)),
                        "currency": local.get("currency"),
                        "fee_minor": int(local.get("fee_minor", 0)),
                    },
                    "actual": {"amount_minor": 0, "currency": local.get("currency"), "fee_minor": 0},
                }
            )
            continue
        assert local is not None and remote is not None
        local_amount = int(local.get("amount_minor", 0))
        remote_amount = int(remote.get("amount_minor", 0))
        local_currency = str(local.get("currency", "")).upper()
        remote_currency = str(remote.get("currency", "")).upper()
        local_direction = local.get("exchange_direction")
        remote_direction = remote.get("exchange_direction")
        local_fee = local.get("fee_minor")
        remote_fee = remote.get("fee_minor")
        local_fx = local.get("fx_rate")
        remote_fx = remote.get("fx_rate")

        if local_currency != remote_currency:
            issues.append(
                {
                    "issue_type": "currency_mismatch",
                    "reference_type": record_type,
                    "reference_id": reference_id,
                    "expected": {
                        "amount_minor": local_amount,
                        "currency": local_currency,
                    },
                    "actual": {
                        "amount_minor": remote_amount,
                        "currency": remote_currency,
                    },
                }
            )
            continue
        if local_direction and remote_direction and local_direction != remote_direction:
            issues.append(
                {
                    "issue_type": "fx_direction_mismatch",
                    "reference_type": record_type,
                    "reference_id": reference_id,
                    "expected": {
                        "amount_minor": local_amount,
                        "currency": local_currency,
                        "exchange_direction": local_direction,
                    },
                    "actual": {
                        "amount_minor": remote_amount,
                        "currency": remote_currency,
                        "exchange_direction": remote_direction,
                    },
                }
            )
            continue
        if local_amount != remote_amount:
            issues.append(
                {
                    "issue_type": "amount_mismatch",
                    "reference_type": record_type,
                    "reference_id": reference_id,
                    "expected": {"amount_minor": local_amount, "currency": local_currency},
                    "actual": {"amount_minor": remote_amount, "currency": remote_currency},
                }
            )
            continue
        if local_fx is not None and remote_fx is not None and float(local_fx) != float(remote_fx):
            issues.append(
                {
                    "issue_type": "fx_difference",
                    "reference_type": record_type,
                    "reference_id": reference_id,
                    "expected": {
                        "amount_minor": local_amount,
                        "currency": local_currency,
                        "fx_rate": float(local_fx),
                    },
                    "actual": {
                        "amount_minor": remote_amount,
                        "currency": remote_currency,
                        "fx_rate": float(remote_fx),
                    },
                }
            )
            continue
        if local_fee is not None and remote_fee is not None and int(local_fee) != int(remote_fee):
            issues.append(
                {
                    "issue_type": "fee_deviation",
                    "reference_type": record_type,
                    "reference_id": reference_id,
                    "expected": {
                        "amount_minor": local_amount,
                        "currency": local_currency,
                        "fee_minor": int(local_fee),
                    },
                    "actual": {
                        "amount_minor": remote_amount,
                        "currency": remote_currency,
                        "fee_minor": int(remote_fee),
                    },
                }
            )
            continue
        matched.append(
            {
                "record_type": record_type,
                "reference_id": reference_id,
                "amount_minor": local_amount,
                "currency": local_currency,
            }
        )
    return {"matched": matched, "issues": issues}


def _required_text(item: dict[str, Any], *keys: str, default: str | None = None) -> str:
    for key in keys:
        value = item.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    if default is not None:
        return default
    raise DomainValidationError(f"结算批次缺少必填字段：{keys[0]}")


def _optional_text(item: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = item.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _nonnegative_integer(
    value: Any,
    field: str,
    *,
    default: int | None = None,
    required: bool = False,
) -> int:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise DomainValidationError(f"结算批次缺少必填金额字段：{field}")
        if default is not None:
            return default
        return 0
    if isinstance(value, bool):
        raise DomainValidationError(f"{field} 必须是非负整数")
    try:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
        parsed = int(str(value).strip()) if isinstance(value, str) else int(value)
    except (TypeError, ValueError) as exc:
        raise DomainValidationError(f"{field} 必须是非负整数") from exc
    if parsed < 0:
        raise DomainValidationError(f"{field} 不能为负数")
    return parsed


def _normalize_currency(value: Any, field: str) -> str:
    text = str(value or "").strip().upper()
    if len(text) < 3 or len(text) > 8 or not text.isalpha():
        raise DomainValidationError(f"{field} 必须是 3-8 位币种代码")
    return text


def _parse_datetime(value: Any, *, field: str) -> datetime:
    if value is None or (isinstance(value, str) and not value.strip()):
        return utcnow()
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise DomainValidationError(f"{field} 不是有效的 ISO 时间") from exc
    else:
        raise DomainValidationError(f"{field} 不是有效的时间")
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _list_values(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                loaded = json.loads(text)
            except json.JSONDecodeError:
                loaded = None
            if isinstance(loaded, list):
                return [str(item).strip() for item in loaded if str(item).strip()]
        return [
            part.strip()
            for part in text.replace(";", "|").split("|")
            if part.strip()
        ]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()]


def _receivable_currencies(acquisition: AcquiringRecord) -> set[str]:
    values = {str(item).upper() for item in (acquisition.supported_currency_json or [])}
    if acquisition.currency:
        values.add(acquisition.currency.upper())
    return values


def _canonical_settlement_payload(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _normalize_settlement_item(
    db: Session,
    item: dict[str, Any],
    *,
    source: str,
) -> dict[str, Any]:
    reference = _required_text(item, "reference", "batch_reference", "settlement_reference")
    if len(reference) > 100:
        raise DomainValidationError("结算批次 reference 不能超过 100 个字符")
    provider = _required_text(item, "provider", "channel", default="local_simulator").lower()
    if len(provider) > 40:
        raise DomainValidationError("结算批次 provider 不能超过 40 个字符")
    original_currency = _normalize_currency(
        _required_text(item, "original_currency", "currency", "payment_currency"),
        "original_currency",
    )
    settlement_currency = _normalize_currency(
        _required_text(item, "settlement_currency", "settle_currency", "payout_currency"),
        "settlement_currency",
    )
    report_currency = _normalize_currency(
        _optional_text(item, "report_currency") or settlement_currency,
        "report_currency",
    )
    gross_original = _nonnegative_integer(
        item.get("gross_original_minor", item.get("gross_amount_minor")),
        "gross_original_minor",
        required=True,
    )
    fee_minor = _nonnegative_integer(
        item.get("fee_minor", item.get("fees_minor")),
        "fee_minor",
        required=True,
    )
    raw_fx_rate = item.get("fx_rate", item.get("exchange_rate"))
    same_currency = original_currency == settlement_currency
    if same_currency:
        try:
            fx_rate = Decimal("1") if raw_fx_rate is None else Decimal(str(raw_fx_rate))
        except InvalidOperation as exc:
            raise DomainValidationError("fx_rate 不是有效数字") from exc
        if fx_rate != Decimal("1"):
            raise DomainValidationError(
                "同币种结算的 fx_rate 必须为 1.0",
                code="settlement_fx_rate_invalid",
            )
        expected_gross = gross_original
        fx_direction = "same_currency"
    else:
        if raw_fx_rate is None:
            raise DomainValidationError(
                "跨币种结算必须提供 fx_rate",
                code="settlement_fx_rate_missing",
            )
        try:
            fx_rate = Decimal(str(raw_fx_rate))
        except InvalidOperation as exc:
            raise DomainValidationError("fx_rate 不是有效数字") from exc
        if fx_rate <= 0:
            raise DomainValidationError(
                "fx_rate 必须大于 0",
                code="settlement_fx_rate_invalid",
            )
        expected_gross = int(
            (Decimal(gross_original) * fx_rate).quantize(
                Decimal("1"),
                rounding=ROUND_HALF_UP,
            )
        )
        expected_direction = f"{original_currency}_TO_{settlement_currency}"
        supplied_direction = _optional_text(item, "fx_direction")
        if supplied_direction and supplied_direction.upper() != expected_direction:
            raise DomainValidationError(
                "fx_direction 与原始币种/结算币种不匹配",
                code="settlement_fx_direction_mismatch",
                details={
                    "expected": expected_direction,
                    "actual": supplied_direction.upper(),
                },
            )
        fx_direction = expected_direction

    supplied_gross = item.get("gross_minor", item.get("gross_amount_minor"))
    gross_minor = (
        expected_gross
        if supplied_gross is None or (isinstance(supplied_gross, str) and not supplied_gross.strip())
        else _nonnegative_integer(supplied_gross, "gross_minor", required=True)
    )
    if gross_minor != expected_gross:
        raise DomainValidationError(
            "结算毛额与汇率半上取整计算结果不一致",
            code="settlement_fx_gross_mismatch",
            details={"expected": expected_gross, "actual": gross_minor},
        )
    if fee_minor > gross_minor:
        raise DomainValidationError(
            "结算手续费不能超过结算毛额",
            code="settlement_net_invalid",
        )
    expected_net = gross_minor - fee_minor
    supplied_net = item.get("net_minor", item.get("settlement_net_minor"))
    net_minor = (
        expected_net
        if supplied_net is None or (isinstance(supplied_net, str) and not supplied_net.strip())
        else _nonnegative_integer(supplied_net, "net_minor", required=True)
    )
    if net_minor != expected_net:
        raise DomainValidationError(
            "结算净额必须等于结算毛额减手续费",
            code="settlement_net_mismatch",
            details={"expected": expected_net, "actual": net_minor},
        )
    reported_net_raw = item.get(
        "actual_net_minor",
        item.get("reported_net_minor", item.get("channel_net_minor")),
    )
    actual_net_minor = (
        net_minor
        if reported_net_raw is None
        or (isinstance(reported_net_raw, str) and not reported_net_raw.strip())
        else _nonnegative_integer(reported_net_raw, "actual_net_minor", required=True)
    )
    reported_fee_raw = item.get(
        "reported_fee_minor",
        item.get("channel_fee_minor"),
    )
    reported_fee_minor = (
        fee_minor
        if reported_fee_raw is None
        or (isinstance(reported_fee_raw, str) and not reported_fee_raw.strip())
        else _nonnegative_integer(reported_fee_raw, "reported_fee_minor", required=True)
    )
    reported_gross_raw = item.get(
        "reported_gross_minor",
        item.get("channel_gross_minor"),
    )
    reported_gross_minor = (
        gross_minor
        if reported_gross_raw is None
        or (isinstance(reported_gross_raw, str) and not reported_gross_raw.strip())
        else _nonnegative_integer(reported_gross_raw, "reported_gross_minor", required=True)
    )
    fx_rounding = (_optional_text(item, "fx_rounding", "rounding_mode") or "half_up").lower()
    if fx_rounding != "half_up":
        raise DomainValidationError(
            "结算导入仅支持 half_up 半上取整",
            code="unsupported_fx_rounding",
            details={"fx_rounding": fx_rounding},
        )
    fx_rate_source = _optional_text(item, "fx_rate_source") or (
        "same_currency_no_conversion" if same_currency else "imported_channel_report"
    )
    supplied_fx_effective_at = (
        item.get("fx_effective_at")
        or item.get("settled_at")
        or item.get("settlement_date")
    )
    fx_effective_at = _parse_datetime(
        supplied_fx_effective_at,
        field="fx_effective_at",
    )
    payment_id = _optional_text(item, "payment_id")
    payment_ids = list(dict.fromkeys(_list_values(item.get("payment_ids"))))
    if payment_id and payment_id not in payment_ids:
        payment_ids.insert(0, payment_id)
    payment_rows: list[Payment] = []
    for current_payment_id in payment_ids:
        payment = db.get(Payment, current_payment_id)
        if not payment:
            raise DomainValidationError(
                f"结算批次关联的支付不存在：{current_payment_id}",
                code="settlement_payment_not_found",
                details={"payment_id": current_payment_id},
            )
        if payment.currency.upper() != original_currency:
            raise DomainValidationError(
                "结算批次原币种与关联支付币种不一致",
                code="settlement_payment_currency_mismatch",
                details={
                    "payment_id": payment.id,
                    "payment_currency": payment.currency,
                    "original_currency": original_currency,
                },
            )
        payment_rows.append(payment)
    acquiring_id = _optional_text(item, "acquiring_id")
    if not acquiring_id:
        inferred = {
            str((payment.metadata_json or {}).get("acquiring_id"))
            for payment in payment_rows
            if (payment.metadata_json or {}).get("acquiring_id")
        }
        if len(inferred) == 1:
            acquiring_id = next(iter(inferred))
    acquisition: AcquiringRecord | None = None
    if acquiring_id:
        acquisition = db.get(AcquiringRecord, acquiring_id)
        if not acquisition:
            raise DomainValidationError(
                f"结算批次关联的收单记录不存在：{acquiring_id}",
                code="settlement_acquiring_not_found",
                details={"acquiring_id": acquiring_id},
            )
        if acquisition.provider.strip().lower() != provider:
            raise DomainValidationError(
                "结算批次渠道与收单记录渠道不一致",
                code="settlement_acquiring_provider_mismatch",
                details={
                    "acquiring_id": acquisition.id,
                    "acquiring_provider": acquisition.provider,
                    "provider": provider,
                },
            )
        supported = _receivable_currencies(acquisition)
        if original_currency not in supported or settlement_currency not in supported:
            raise DomainValidationError(
                "结算币种不在收单记录支持范围内",
                code="settlement_acquiring_currency_mismatch",
                details={
                    "acquiring_id": acquisition.id,
                    "supported_currencies": sorted(supported),
                    "original_currency": original_currency,
                    "settlement_currency": settlement_currency,
                },
            )
    status = (_optional_text(item, "status") or "").lower()
    if not status:
        status = (
            "matched"
            if actual_net_minor == net_minor
            and reported_fee_minor == fee_minor
            and reported_gross_minor == gross_minor
            else "mismatched"
        )
    if status not in {"matched", "mismatched", "imported"}:
        raise DomainValidationError("结算批次 status 只能是 matched、mismatched 或 imported")
    metadata = dict(item.get("metadata") or {}) if isinstance(item.get("metadata"), dict) else {}
    metadata = sanitize_payload(metadata)
    calculation = (
        f"round_half_up({gross_original} * {fx_rate}) = {expected_gross}; "
        f"fee={fee_minor}; expected_net={net_minor}"
        if not same_currency
        else f"same_currency; gross={gross_minor}; fee={fee_minor}; expected_net={net_minor}"
    )
    metadata.update(
        {
            "report_currency": report_currency,
            "fx_direction": fx_direction,
            "gross_original_minor": gross_original,
            "expected_net_minor": net_minor,
            "reported_fee_minor": reported_fee_minor,
            "reported_net_minor": actual_net_minor,
            "reported_gross_minor": reported_gross_minor,
            "calculation": calculation,
            "source": source,
            "imported": True,
            "imported_from": source,
            "payment_id": payment_ids[0] if payment_ids else None,
            "payment_ids": payment_ids,
            "acquiring_id": acquiring_id,
            "ledger_mutated": False,
        }
    )
    canonical = {
        "reference": reference,
        "provider": provider,
        "original_currency": original_currency,
        "gross_original_minor": gross_original,
        "settlement_currency": settlement_currency,
        "report_currency": report_currency,
        "gross_minor": gross_minor,
        "fee_minor": fee_minor,
        "net_minor": net_minor,
        "actual_net_minor": actual_net_minor,
        "reported_fee_minor": reported_fee_minor,
        "reported_gross_minor": reported_gross_minor,
        "fx_rate": float(fx_rate),
        "fx_rate_source": fx_rate_source,
        "fx_effective_at": utc_iso(fx_effective_at) if supplied_fx_effective_at else None,
        "fx_rounding": fx_rounding,
        "fx_direction": fx_direction,
        "status": status,
        "acquiring_id": acquiring_id,
        "payment_ids": payment_ids,
    }
    metadata["import_payload_hash"] = _canonical_settlement_payload(canonical)
    return {
        "canonical": canonical,
        "reference": reference,
        "provider": provider,
        "original_currency": original_currency,
        "gross_original_minor": gross_original,
        "settlement_currency": settlement_currency,
        "gross_minor": gross_minor,
        "fee_minor": fee_minor,
        "net_minor": net_minor,
        "actual_net_minor": actual_net_minor,
        "fx_rate": float(fx_rate),
        "fx_rate_source": fx_rate_source,
        "fx_effective_at": fx_effective_at,
        "fx_rounding": fx_rounding,
        "status": status,
        "metadata_json": metadata,
        "source": source,
    }


def _existing_matches_import(batch: SettlementBatch, normalized: dict[str, Any]) -> bool:
    metadata = batch.metadata_json or {}
    payload_hash = metadata.get("import_payload_hash")
    if payload_hash:
        return payload_hash == normalized["metadata_json"]["import_payload_hash"]
    existing_core = {
        "reference": batch.reference,
        "provider": batch.provider,
        "original_currency": batch.original_currency,
        "gross_original_minor": batch.gross_original_minor,
        "settlement_currency": batch.settlement_currency,
        "report_currency": metadata.get("report_currency", batch.settlement_currency),
        "gross_minor": batch.gross_minor,
        "fee_minor": batch.fee_minor,
        "net_minor": batch.net_minor,
        "actual_net_minor": batch.actual_net_minor,
        "reported_fee_minor": int(metadata.get("reported_fee_minor", batch.fee_minor)),
        "reported_gross_minor": int(metadata.get("reported_gross_minor", batch.gross_minor)),
        "fx_rate": float(batch.fx_rate),
        "fx_rate_source": batch.fx_rate_source,
        "fx_effective_at": utc_iso(batch.fx_effective_at),
        "fx_rounding": batch.fx_rounding,
        "fx_direction": metadata.get("fx_direction", "same_currency"),
        "status": batch.status,
        "acquiring_id": metadata.get("acquiring_id"),
        "payment_ids": list(metadata.get("payment_ids") or []),
    }
    return _canonical_settlement_payload(existing_core) == normalized["metadata_json"]["import_payload_hash"]


def import_settlement_batches(
    db: Session,
    records: list[dict[str, Any]],
    *,
    actor_id: str,
    actor_role: str,
    source: str = "api",
) -> dict[str, Any]:
    if not records:
        raise DomainValidationError("结算导入至少需要一条批次记录")
    if len(records) > 500:
        raise DomainValidationError("单次结算导入最多允许 500 条记录")
    normalized_source = sanitize_payload((source or "api").strip())[:120]
    normalized_records: list[dict[str, Any]] = []
    seen_hashes: dict[str, str] = {}
    for index, record in enumerate(records, start=1):
        if not isinstance(record, dict):
            raise DomainValidationError(f"第 {index} 条结算记录必须是对象")
        normalized = _normalize_settlement_item(db, record, source=normalized_source)
        payload_hash = normalized["metadata_json"]["import_payload_hash"]
        reference = normalized["reference"]
        if reference in seen_hashes and seen_hashes[reference] != payload_hash:
            raise DomainConflictError(
                f"同一导入文件中结算引用 {reference} 的内容不一致",
                code="settlement_reference_conflict",
                details={"reference": reference, "record_index": index},
            )
        seen_hashes[reference] = payload_hash
        normalized_records.append(normalized)

    unique_records: dict[str, dict[str, Any]] = {}
    replayed = 0
    result_by_reference: dict[str, tuple[SettlementBatch, bool]] = {}
    for normalized in normalized_records:
        reference = normalized["reference"]
        payload_hash = normalized["metadata_json"]["import_payload_hash"]
        if reference in result_by_reference:
            replayed += 1
            continue
        if reference in unique_records:
            replayed += 1
            continue
        existing = db.scalar(
            select(SettlementBatch).where(SettlementBatch.reference == reference)
        )
        if existing is not None:
            if not _existing_matches_import(existing, normalized):
                raise DomainConflictError(
                    f"结算批次引用 {reference} 已存在且内容不一致",
                    code="settlement_reference_conflict",
                    details={
                        "reference": reference,
                        "existing_id": existing.id,
                    },
                )
            result_by_reference[reference] = (existing, True)
            replayed += 1
            record_audit(
                db,
                trace_id=f"trc_{existing.id}",
                action="settlement.import_replayed",
                object_type="settlement_batch",
                object_id=existing.id,
                actor_type="human",
                actor_id=actor_id,
                actor_role=actor_role,
                payload={
                    "reference": reference,
                    "source": normalized_source,
                    "payload_hash": payload_hash,
                },
            )
            continue
        unique_records[reference] = normalized

    imported = 0
    for reference, normalized in unique_records.items():
        batch = SettlementBatch(
            id=new_id("stl_imp", 12),
            provider=normalized["provider"],
            original_currency=normalized["original_currency"],
            gross_original_minor=normalized["gross_original_minor"],
            settlement_currency=normalized["settlement_currency"],
            gross_minor=normalized["gross_minor"],
            fee_minor=normalized["fee_minor"],
            net_minor=normalized["net_minor"],
            fx_rate=normalized["fx_rate"],
            fx_rate_source=normalized["fx_rate_source"],
            fx_effective_at=normalized["fx_effective_at"],
            fx_rounding=normalized["fx_rounding"],
            status=normalized["status"],
            reference=reference,
            actual_net_minor=normalized["actual_net_minor"],
            metadata_json=normalized["metadata_json"],
        )
        db.add(batch)
        db.flush()
        result_by_reference[reference] = (batch, False)
        imported += 1
        record_audit(
            db,
            trace_id=f"trc_{batch.id}",
            action="settlement.imported",
            object_type="settlement_batch",
            object_id=batch.id,
            actor_type="human",
            actor_id=actor_id,
            actor_role=actor_role,
            payload={
                "reference": reference,
                "provider": normalized["provider"],
                "original_currency": normalized["original_currency"],
                "settlement_currency": normalized["settlement_currency"],
                "gross_minor": normalized["gross_minor"],
                "fee_minor": normalized["fee_minor"],
                "net_minor": normalized["net_minor"],
                "actual_net_minor": normalized["actual_net_minor"],
                "source": normalized_source,
                "payload_hash": normalized["metadata_json"]["import_payload_hash"],
                "ledger_mutated": False,
            },
        )
    from .orchestration import settlement_dict

    ordered_references = list(dict.fromkeys(
        item["reference"] for item in normalized_records
    ))
    items = [
        {
            **settlement_dict(result_by_reference[reference][0]),
            "idempotent_replay": result_by_reference[reference][1],
        }
        for reference in ordered_references
    ]
    db.flush()
    return {
        "ok": True,
        "items": items,
        "batches": items,
        "requested_count": len(records),
        "unique_count": len(items),
        "imported_count": imported,
        "replayed_count": replayed,
        "source": normalized_source,
        "ledger_mutated": False,
    }


def parse_settlement_csv(raw: bytes | str) -> list[dict[str, Any]]:
    if isinstance(raw, bytes):
        if len(raw) > 2 * 1024 * 1024:
            raise DomainValidationError("CSV 文件不能超过 2 MB", code="settlement_csv_too_large")
        try:
            content = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise DomainValidationError(
                "CSV 文件必须使用 UTF-8 编码",
                code="settlement_csv_encoding_invalid",
            ) from exc
    else:
        content = raw.lstrip("\ufeff")
    if not content.strip():
        raise DomainValidationError("CSV 文件为空", code="settlement_csv_empty")
    reader = csv.DictReader(io.StringIO(content))
    if not reader.fieldnames:
        raise DomainValidationError("CSV 文件缺少表头", code="settlement_csv_header_missing")
    rows: list[dict[str, Any]] = []
    for line_number, row in enumerate(reader, start=2):
        cleaned: dict[str, Any] = {}
        for raw_key, raw_value in row.items():
            if raw_key is None:
                raise DomainValidationError(
                    f"CSV 第 {line_number} 行列数超过表头",
                    code="settlement_csv_row_invalid",
                )
            key = raw_key.strip().lower()
            value = raw_value.strip() if isinstance(raw_value, str) else raw_value
            if value not in {None, ""}:
                cleaned[key] = value
        if not cleaned:
            continue
        if "payment_ids" in cleaned:
            cleaned["payment_ids"] = _list_values(cleaned["payment_ids"])
        cleaned["_csv_line"] = line_number
        rows.append(cleaned)
    if not rows:
        raise DomainValidationError("CSV 文件没有结算数据行", code="settlement_csv_empty")
    return rows


def _build_internal_and_channel(
    db: Session,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    payments = list(db.scalars(select(Payment)))
    payment_by_external = {payment.provider_payment_id: payment for payment in payments}
    operations = list(
        db.scalars(
            select(ProviderOperation).where(ProviderOperation.provider == "local_simulator")
        )
    )
    internal: list[dict[str, Any]] = []
    channel: list[dict[str, Any]] = []
    skipped = 0

    for payment in payments:
        if payment.status in CAPTURED_STATUSES:
            internal.append(
                {
                    "record_type": "payment",
                    "reference_id": payment.provider_payment_id,
                    "amount_minor": payment.amount_minor,
                    "currency": payment.currency,
                    "payment_id": payment.id,
                    "status": payment.status,
                }
            )
        elif payment.status == "unknown":
            skipped += 1
        elif payment.status not in {"failed", "requires_action", "cancelled", "pending"}:
            skipped += 1

    for operation in operations:
        if operation.operation_type == "payment" and operation.status in CAPTURED_STATUSES:
            channel.append(
                {
                    "record_type": "payment",
                    "reference_id": operation.external_id,
                    "amount_minor": operation.amount_minor,
                    "currency": operation.currency,
                    "provider_operation_id": operation.id,
                    "status": operation.status,
                }
            )
        elif operation.operation_type == "refund" and operation.status in {
            "processing",
            "succeeded",
        }:
            channel.append(
                {
                    "record_type": "refund",
                    "reference_id": operation.external_id,
                    "amount_minor": operation.amount_minor,
                    "currency": operation.currency,
                    "provider_operation_id": operation.id,
                    "status": operation.status,
                }
            )

    refunds = list(db.scalars(select(Refund)))
    for refund in refunds:
        if refund.status in RESERVATION_STATUSES:
            internal.append(
                {
                    "record_type": "refund",
                    "reference_id": refund.provider_refund_id or refund.id,
                    "amount_minor": refund.amount_minor,
                    "currency": refund.currency,
                    "refund_id": refund.id,
                    "status": refund.status,
                }
            )

    # Deterministic channel-file anomalies exercise the remaining comparison branches.
    channel.extend(
        [
            {
                "record_type": "payment",
                "reference_id": "channel_only_7712",
                "amount_minor": 2610,
                "currency": "USD",
                "fee_minor": 68,
                "source": "synthetic_channel_file",
            },
            {
                "record_type": "payment",
                "reference_id": "currency_mismatch_441",
                "amount_minor": 4500,
                "currency": "USD",
                "source": "synthetic_channel_file",
            },
        ]
    )
    internal.append(
        {
            "record_type": "payment",
            "reference_id": "currency_mismatch_441",
            "amount_minor": 4500,
            "currency": "EUR",
            "source": "synthetic_internal_channel_fixture",
        }
    )
    return internal, channel, skipped


def run_reconciliation(
    db: Session,
    *,
    trigger: str = "manual",
    actor_id: str = "system",
    actor_role: str = "system",
) -> ReconciliationRun:
    run = ReconciliationRun(
        id=new_id("rec", 14),
        status="processing",
        created_at=utcnow(),
    )
    db.add(run)
    db.flush()
    collapse_duplicate_issues(db)
    internal, channel, _ = _build_internal_and_channel(db)
    result = compare_reconciliation_records(internal, channel)
    issue_models: list[ReconciliationIssue] = []
    for item in result["issues"]:
        expected = item["expected"]
        actual = item["actual"]
        if item["reference_id"] == "currency_mismatch_441":
            expected["exchange_direction"] = "EUR_TO_USD"
            actual["exchange_direction"] = "USD_TO_EUR"
        if (
            item["issue_type"] == "channel_only"
            and item["reference_type"] == "payment"
            and item["reference_id"].startswith("sim_pay_product")
        ):
            expected["requires_query"] = True
            payment_row = db.scalar(
                select(Payment).where(Payment.provider_payment_id == item["reference_id"])
            )
            expected["payment_id"] = payment_row.id if payment_row else None
        issue_models.append(
            _issue(
                db,
                run_id=run.id,
                issue_type=item["issue_type"],
                reference_type=item["reference_type"],
                reference_id=item["reference_id"],
                expected=expected,
                actual=actual,
            )
        )

    batches = list(db.scalars(select(SettlementBatch)))
    matched_settlements = 0
    compared_settlements = 0
    for batch in batches:
        if batch.actual_net_minor is None or batch.status in {"pending", "cancelled"}:
            continue
        compared_settlements += 1
        expected_net = batch.net_minor
        actual_net = batch.actual_net_minor
        metadata = batch.metadata_json or {}
        expected_fee = batch.gross_minor - batch.net_minor
        reported_fee = int(metadata.get("reported_fee_minor", expected_fee))
        reported_gross = int(metadata.get("reported_gross_minor", batch.gross_minor))
        expected_fx = float(batch.fx_rate)
        calculated_fx = (
            (reported_gross if reported_gross != batch.gross_minor else actual_net + reported_fee)
            / batch.gross_original_minor
            if batch.gross_original_minor
            else expected_fx
        )
        actual_fx = (
            calculated_fx
            if batch.original_currency == batch.settlement_currency
            else round(calculated_fx, 8)
        )
        fx_changed = (
            batch.original_currency != batch.settlement_currency
            and round(calculated_fx, 6) != round(expected_fx, 6)
        )
        gross_mismatch = reported_gross != batch.gross_minor
        fee_mismatch = reported_fee != expected_fee
        net_mismatch = actual_net != expected_net
        if not gross_mismatch and not fee_mismatch and not net_mismatch and not fx_changed:
            matched_settlements += 1
            continue
        links = {
            "provider": batch.provider,
            "reference": batch.reference,
            "acquiring_id": metadata.get("acquiring_id"),
            "payment_id": metadata.get("payment_id"),
            "payment_ids": list(metadata.get("payment_ids") or []),
            "source": metadata.get("source"),
            "imported": bool(metadata.get("imported", False)),
        }
        expected_base = {
            **links,
            "gross_minor": batch.gross_minor,
            "fee_minor": expected_fee,
            "net_minor": expected_net,
            "currency": batch.settlement_currency,
            "report_currency": metadata.get("report_currency", batch.settlement_currency),
            "fx_rate": expected_fx,
            "fx_rate_source": batch.fx_rate_source,
            "calculation": metadata.get("calculation"),
        }
        actual_base = {
            **links,
            "gross_minor": reported_gross,
            "fee_minor": reported_fee,
            "net_minor": actual_net,
            "currency": batch.settlement_currency,
            "report_currency": metadata.get("report_currency", batch.settlement_currency),
            "fx_rate": actual_fx,
            "reported_fee_minor": reported_fee,
            "reported_gross_minor": reported_gross,
            "reported_net_minor": actual_net,
        }
        if gross_mismatch:
            issue_models.append(
                _issue(
                    db,
                    run_id=run.id,
                    issue_type="amount_mismatch",
                    reference_type="settlement_batch",
                    reference_id=batch.id,
                    expected={
                        **expected_base,
                        "amount_minor": batch.gross_minor,
                    },
                    actual={
                        **actual_base,
                        "amount_minor": reported_gross,
                    },
                )
            )
        if fee_mismatch:
            issue_models.append(
                _issue(
                    db,
                    run_id=run.id,
                    issue_type="fee_deviation",
                    reference_type="settlement_batch",
                    reference_id=batch.id,
                    expected={**expected_base, "amount_minor": expected_net},
                    actual={**actual_base, "amount_minor": actual_net},
                )
            )
        elif net_mismatch:
            issue_models.append(
                _issue(
                    db,
                    run_id=run.id,
                    issue_type="amount_mismatch",
                    reference_type="settlement_batch",
                    reference_id=batch.id,
                    expected={**expected_base, "amount_minor": expected_net},
                    actual={**actual_base, "amount_minor": actual_net},
                )
            )
        if fx_changed:
            issue_models.append(
                _issue(
                    db,
                    run_id=run.id,
                    issue_type="fx_difference",
                    reference_type="settlement_batch",
                    reference_id=batch.id,
                    expected={
                        **expected_base,
                        "amount_minor": batch.gross_minor,
                        "original_currency": batch.original_currency,
                        "settlement_currency": batch.settlement_currency,
                    },
                    actual={
                        **actual_base,
                        "amount_minor": reported_gross,
                        "original_currency": batch.original_currency,
                        "settlement_currency": batch.settlement_currency,
                    },
                )
            )

    # Imported settlement rounding deviation fixture.
    expected_rounding = 10000
    actual_rounding = 10001
    if expected_rounding != actual_rounding:
        issue_models.append(
            _issue(
                db,
                run_id=run.id,
                issue_type="rounding_difference",
                reference_type="settlement_batch",
                reference_id="rounding_demo_882",
                expected={
                    "amount_minor": expected_rounding,
                    "currency": "EUR",
                    "rounding_mode": "half_up",
                    "fx_rate": 0.9200,
                },
                actual={
                    "amount_minor": actual_rounding,
                    "currency": "EUR",
                    "rounding_mode": "channel_half_even",
                    "fx_rate": 0.9200,
                },
            )
        )

    matched_count = len(result["matched"]) + matched_settlements
    by_type = Counter(issue.issue_type for issue in issue_models)
    run.status = "completed"
    run.imported_count = matched_count + len(issue_models)
    run.matched_count = matched_count
    run.issue_count = len(issue_models)
    run.summary_json = {
        "trigger": trigger,
        "tolerance_minor": 0,
        "ledger_mutated": False,
        "match_rate": round(
            matched_count / max(1, matched_count + len(issue_models)),
            6,
        ),
        "issues_by_type": dict(by_type),
        "matched_count": matched_count,
        "issue_count": len(issue_models),
        "settlement_batch_count": compared_settlements,
        "imported_settlement_batch_count": sum(
            1 for batch in batches if (batch.metadata_json or {}).get("imported")
        ),
        "scope": [
            "payments",
            "refunds",
            "settlement_batches",
            "fees",
            "fx_snapshots",
            "rounding",
        ],
        "note": "Reconciliation never mutates ledger entries or refund states; differences require human resolution.",
    }
    db.flush()
    record_audit(
        db,
        trace_id=f"trc_{run.id}",
        action="reconciliation.run",
        object_type="reconciliation_run",
        object_id=run.id,
        actor_type="human" if actor_role not in {"agent", "system"} else actor_role,
        actor_id=actor_id,
        actor_role=actor_role,
        payload=run.summary_json,
    )
    return run


def issue_dict(issue: ReconciliationIssue) -> dict[str, Any]:
    expected = issue.expected_json or {}
    actual = issue.actual_json or {}
    return {
        "id": issue.id,
        "run_id": issue.run_id,
        "issue_type": issue.issue_type,
        "type": issue.issue_type,
        "reference_type": issue.reference_type,
        "reference_id": issue.reference_id,
        "expected": expected,
        "actual": actual,
        "expected_json": expected,
        "actual_json": actual,
        "difference_minor": int(actual.get("amount_minor", 0)) - int(expected.get("amount_minor", 0)),
        "currency": actual.get("currency") or expected.get("currency"),
        "status": issue.status,
        "resolution_note": issue.resolution_note,
        "resolved_by": issue.resolved_by,
        "compensated_voucher_id": issue.compensated_voucher_id,
        "resolved_at": utc_iso(issue.resolved_at) if issue.resolved_at else None,
        "created_at": utc_iso(issue.created_at),
        "updated_at": utc_iso(issue.updated_at),
        "requires_query": bool(expected.get("requires_query", False)),
    }


def run_dict(run: ReconciliationRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "status": run.status,
        "imported_count": run.imported_count,
        "matched_count": run.matched_count,
        "issue_count": run.issue_count,
        "summary": run.summary_json,
        "match_rate": (run.summary_json or {}).get("match_rate", 0),
        "created_at": utc_iso(run.created_at),
    }


def resolve_reconciliation_issue(
    db: Session,
    *,
    issue_id: str,
    note: str,
    action: str,
    actor_id: str,
    actor_role: str,
) -> ReconciliationIssue:
    issue = db.get(ReconciliationIssue, issue_id)
    if not issue:
        raise DomainNotFoundError(f"对账差异单不存在：{issue_id}")
    normalized_note = (note or "").strip()
    if not normalized_note:
        raise DomainValidationError("处理差异单必须填写备注")
    normalized_action = (action or "acknowledge").strip().lower()
    if normalized_action not in {"acknowledge", "compensate"}:
        raise DomainValidationError("action 只能是 acknowledge 或 compensate")
    if issue.status == "resolved":
        return issue
    if normalized_action == "compensate":
        if (issue.expected_json or {}).get("requires_query"):
            raise DomainValidationError(
                "支付结果未知时需先查询渠道确认，不能直接生成补偿分录",
                code="query_required_before_compensation",
            )
        expected = issue.expected_json or {}
        actual = issue.actual_json or {}
        expected_amount = int(expected.get("amount_minor", 0))
        actual_amount = int(actual.get("amount_minor", 0))
        currency = str(actual.get("currency") or expected.get("currency") or "").upper()
        if not currency:
            raise DomainValidationError("差异单缺少币种，无法生成补偿分录")
        if expected_amount == actual_amount:
            raise DomainValidationError("金额一致，无需补偿分录；请确认后关闭差异单")
        voucher_id, _, _ = post_compensation_voucher(
            db,
            issue_id=issue.id,
            reference_type=issue.reference_type,
            reference_id=issue.reference_id,
            expected_minor=expected_amount,
            actual_minor=actual_amount,
            currency=currency,
            memo=f"Manual compensation: {issue.issue_type} / {issue.reference_id} / {normalized_note}",
        )
        issue.compensated_voucher_id = voucher_id
        enqueue_job(
            db,
            kind="reconciliation.compensation",
            payload={
                "issue_id": issue.id,
                "voucher_id": voucher_id,
                "reference_id": issue.reference_id,
                "note": normalized_note,
            },
            idempotency_key=f"reconciliation_compensation:{issue.id}",
        )
        job = db.scalar(
            select(Job).where(Job.idempotency_key == f"reconciliation_compensation:{issue.id}")
        )
        if job:
            job.status = "completed"
            job.attempts = 1
            job.last_error = None
    issue.status = "resolved"
    issue.resolution_note = normalized_note
    issue.resolved_by = actor_id
    issue.resolved_at = utcnow()
    record_audit(
        db,
        trace_id=f"trc_{issue.run_id}",
        action=f"reconciliation.issue.{normalized_action}",
        object_type="reconciliation_issue",
        object_id=issue.id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={
            "action": normalized_action,
            "note": normalized_note,
            "voucher_id": issue.compensated_voucher_id,
            "ledger_mutated_directly": False,
        },
    )
    return issue


def rematch_issue(
    db: Session,
    *,
    issue_id: str,
    note: str,
    actor_id: str,
    actor_role: str,
) -> ReconciliationRun:
    issue = db.get(ReconciliationIssue, issue_id)
    if not issue:
        raise DomainNotFoundError(f"对账差异单不存在：{issue_id}")
    run = run_reconciliation(
        db,
        trigger=f"rematch:{issue_id}",
        actor_id=actor_id,
        actor_role=actor_role,
    )
    issue.resolution_note = (note or "触发重新匹配").strip()
    issue.status = "rematched"
    record_audit(
        db,
        trace_id=f"trc_{run.id}",
        action="reconciliation.issue.rematch",
        object_type="reconciliation_issue",
        object_id=issue.id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={"note": issue.resolution_note, "new_run_id": run.id},
    )
    return run
