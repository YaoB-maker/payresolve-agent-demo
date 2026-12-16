from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import DateTime, func, inspect, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import Base, drop_immutability_guards, engine, install_immutability_guards
from ..models import Alert, AuditEvent, Job, utcnow
from ..services.audit import new_id, record_audit, utc_iso
from .errors import DomainConflictError, DomainNotFoundError, DomainValidationError
from .ledger import trial_balance


BACKUP_FORMAT = "payresolve-logical-backup-v1"
BACKUP_ID_PATTERN = re.compile(r"^bak_[0-9a-f]{8,24}$")
QUEUE_DRILL_PREFIX = "drill.queue_probe"
QUEUE_BACKLOG_ALERT_THRESHOLD = 5
MAX_BACKUP_BYTES = 100 * 1024 * 1024


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _encode_value(value: Any, column: Any) -> Any:
    if value is None:
        return None
    if isinstance(column.type, DateTime):
        if isinstance(value, datetime):
            return utc_iso(value)
        return str(value)
    if isinstance(value, (dict, list, int, float, bool, str)):
        return value
    return str(value)


def _decode_value(value: Any, column: Any) -> Any:
    if value is None:
        return None
    if isinstance(column.type, DateTime):
        if isinstance(value, datetime):
            parsed = value
        else:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    return value


def _row_sort_key(row: dict[str, Any], primary_key_names: list[str]) -> str:
    return _canonical_json([row.get(name) for name in primary_key_names])


def _ledger_summary(tables: dict[str, dict[str, Any]]) -> dict[str, Any]:
    ledger = tables.get("ledger_entries", {})
    rows = ledger.get("rows", [])
    debits: dict[str, int] = {}
    credits: dict[str, int] = {}
    for row in rows:
        currency = str(row.get("currency") or "")
        amount = int(row.get("amount_minor") or 0)
        if row.get("side") == "debit":
            debits[currency] = debits.get(currency, 0) + amount
        elif row.get("side") == "credit":
            credits[currency] = credits.get(currency, 0) + amount
    currencies = sorted(set(debits) | set(credits))
    balanced = all(debits.get(currency, 0) == credits.get(currency, 0) for currency in currencies)
    return {
        "balanced": balanced,
        "entry_count": len(rows),
        "currencies": currencies,
    }


def _snapshot_database() -> tuple[dict[str, dict[str, Any]], str | None]:
    tables: dict[str, dict[str, Any]] = {}
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            table_names = set(inspect(connection).get_table_names())
            schema_revision = None
            if "alembic_version" in table_names:
                revision = connection.exec_driver_sql(
                    "SELECT version_num FROM alembic_version LIMIT 1"
                ).scalar()
                schema_revision = str(revision) if revision is not None else None
            for table in Base.metadata.sorted_tables:
                if table.name not in table_names:
                    continue
                column_names = [column.name for column in table.columns]
                primary_key_names = [column.name for column in table.primary_key.columns]
                result = connection.execute(select(table)).mappings().all()
                rows = [
                    {
                        column.name: _encode_value(row.get(column.name), column)
                        for column in table.columns
                    }
                    for row in result
                ]
                rows.sort(key=lambda row: _row_sort_key(row, primary_key_names))
                tables[table.name] = {
                    "columns": column_names,
                    "primary_key": primary_key_names,
                    "rows": rows,
                }
        finally:
            transaction.rollback()
    return tables, schema_revision


def _backup_document_without_hash(doc: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in doc.items() if key != "file_sha256"}


def _backup_checksum(doc: dict[str, Any]) -> str:
    return _sha256(_canonical_json(_backup_document_without_hash(doc)).encode("utf-8"))


def _backup_path(backup_id: str, *, create_directory: bool = True) -> Path:
    if not BACKUP_ID_PATTERN.fullmatch(backup_id):
        raise DomainValidationError(
            "备份 ID 格式不合法",
            code="invalid_backup_id",
        )
    directory = get_settings().resolved_backup_dir
    if create_directory:
        directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{backup_id}.json"


def _read_backup(backup_id: str) -> tuple[dict[str, Any], Path]:
    path = _backup_path(backup_id, create_directory=False)
    if not path.is_file():
        raise DomainNotFoundError(f"备份不存在：{backup_id}", code="backup_not_found")
    if path.stat().st_size > MAX_BACKUP_BYTES:
        raise DomainValidationError("备份文件超过 100 MB 限制", code="backup_too_large")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DomainConflictError(
            f"备份文件无法解析：{exc}",
            code="backup_corrupted",
        ) from exc
    if not isinstance(doc, dict):
        raise DomainConflictError("备份文件结构损坏", code="backup_corrupted")
    expected = _backup_checksum(doc)
    actual = str(doc.get("file_sha256") or "")
    if actual != expected:
        raise DomainConflictError(
            "备份文件校验和不一致，拒绝恢复",
            code="backup_checksum_mismatch",
            details={"backup_id": backup_id, "expected": expected, "actual": actual},
        )
    if doc.get("format") != BACKUP_FORMAT:
        raise DomainConflictError(
            f"不支持的备份格式：{doc.get('format')}",
            code="unsupported_backup_format",
        )
    if doc.get("id") != backup_id:
        raise DomainConflictError("备份文件名与内部 ID 不一致", code="backup_id_mismatch")
    if not isinstance(doc.get("tables"), dict):
        raise DomainConflictError("备份缺少表数据", code="backup_corrupted")
    return doc, path


def backup_dict(doc: dict[str, Any], *, path: Path | None = None) -> dict[str, Any]:
    created_at = doc.get("created_at")
    summary = (
        f"{doc.get('database_backend', 'database')} 逻辑快照，"
        f"{doc.get('table_count', 0)} 张表、{doc.get('row_count', 0)} 行；"
        f"SHA-256 {str(doc.get('file_sha256', ''))[:12]}…"
    )
    size_bytes = path.stat().st_size if path and path.exists() else doc.get("size_bytes", 0)
    return {
        "id": doc.get("id"),
        "name": doc.get("label") or f"数据库备份 {doc.get('id')}",
        "title": doc.get("label") or "数据库备份",
        "type": "backup",
        "kind": "database_backup",
        "status": "completed",
        "result": "verified",
        "state": "verified",
        "summary": summary,
        "description": summary,
        "note": summary,
        "detail": summary,
        "format": doc.get("format"),
        "database_backend": doc.get("database_backend"),
        "schema_revision": doc.get("schema_revision"),
        "table_count": doc.get("table_count", 0),
        "row_count": doc.get("row_count", 0),
        "size_bytes": size_bytes,
        "checksum": doc.get("file_sha256"),
        "ledger": doc.get("ledger", {}),
        "operator": doc.get("created_by"),
        "created_by": doc.get("created_by"),
        "created_at": created_at,
        "completed_at": created_at,
        "duration_ms": doc.get("duration_ms", 0),
        "local_only": True,
        "cloud_deployed": False,
    }


def list_backups() -> list[dict[str, Any]]:
    directory = get_settings().resolved_backup_dir
    if not directory.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for path in sorted(directory.glob("bak_*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
        fallback_id = path.stem
        try:
            doc, resolved_path = _read_backup(fallback_id)
            items.append(backup_dict(doc, path=resolved_path))
        except DomainConflictError as exc:
            stat = path.stat()
            items.append(
                {
                    "id": fallback_id,
                    "name": f"损坏的备份 {fallback_id}",
                    "title": "损坏的备份",
                    "type": "backup",
                    "kind": "database_backup",
                    "status": "corrupted",
                    "result": "checksum_mismatch",
                    "state": "corrupted",
                    "summary": f"备份文件校验失败：{exc.message}",
                    "description": f"备份文件校验失败：{exc.message}",
                    "note": exc.message,
                    "detail": exc.message,
                    "size_bytes": stat.st_size,
                    "created_at": utc_iso(datetime.fromtimestamp(stat.st_mtime, timezone.utc)),
                    "completed_at": None,
                    "duration_ms": 0,
                    "local_only": True,
                    "cloud_deployed": False,
                }
            )
    return items


def create_backup(
    db: Session,
    *,
    actor_id: str,
    actor_role: str,
    label: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    backup_id = new_id("bak", 12)
    path = _backup_path(backup_id)
    tables, schema_revision = _snapshot_database()
    row_count = sum(len(table["rows"]) for table in tables.values())
    settings = get_settings()
    created_at = utc_iso()
    label_text = (label or "").strip()[:80]
    doc: dict[str, Any] = {
        "format": BACKUP_FORMAT,
        "id": backup_id,
        "label": label_text,
        "created_at": created_at,
        "created_by": actor_id,
        "created_by_role": actor_role,
        "database_backend": settings.database_url.split("://", 1)[0],
        "schema_revision": schema_revision,
        "table_count": len(tables),
        "row_count": row_count,
        "ledger": _ledger_summary(tables),
        "tables": tables,
    }
    temp_path = path.with_suffix(path.suffix + ".tmp")
    try:
        temp_path.write_text(
            json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        doc["duration_ms"] = int(round((time.perf_counter() - started) * 1000))
        doc["size_bytes"] = temp_path.stat().st_size
        doc["file_sha256"] = _backup_checksum(doc)
        temp_path.write_text(
            json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(temp_path, path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        raise
    record_audit(
        db,
        trace_id=f"trc_{backup_id}",
        action="backup.created",
        object_type="database_backup",
        object_id=backup_id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload={
            "format": BACKUP_FORMAT,
            "database_backend": doc["database_backend"],
            "table_count": doc["table_count"],
            "row_count": doc["row_count"],
            "size_bytes": doc["size_bytes"],
            "checksum": doc["file_sha256"],
            "ledger": doc["ledger"],
            "duration_ms": doc["duration_ms"],
            "local_only": True,
        },
    )
    return backup_dict(doc, path=path)


def _validate_backup_shape(doc: dict[str, Any]) -> None:
    current_tables = {table.name: table for table in Base.metadata.sorted_tables}
    backup_tables = doc.get("tables") or {}
    missing = sorted(set(current_tables) - set(backup_tables))
    unexpected = sorted(set(backup_tables) - set(current_tables))
    if missing or unexpected:
        raise DomainConflictError(
            "备份表结构与当前版本不兼容",
            code="backup_schema_mismatch",
            details={"missing_tables": missing, "unexpected_tables": unexpected},
        )
    for table_name, table in current_tables.items():
        payload = backup_tables.get(table_name) or {}
        columns = payload.get("columns")
        expected_columns = [column.name for column in table.columns]
        if columns != expected_columns:
            raise DomainConflictError(
                f"备份表 {table_name} 的列结构与当前版本不兼容",
                code="backup_schema_mismatch",
                details={
                    "table": table_name,
                    "expected_columns": expected_columns,
                    "backup_columns": columns,
                },
            )
        rows = payload.get("rows")
        if not isinstance(rows, list):
            raise DomainConflictError(
                f"备份表 {table_name} 缺少有效行数据",
                code="backup_corrupted",
            )
        for row in rows:
            if not isinstance(row, dict) or set(row) != set(expected_columns):
                raise DomainConflictError(
                    f"备份表 {table_name} 存在损坏的行结构",
                    code="backup_corrupted",
                )


def restore_backup(
    db: Session,
    *,
    backup_id: str,
    actor_id: str,
    actor_role: str,
    reason: str = "manual_restore",
) -> dict[str, Any]:
    doc, path = _read_backup(backup_id)
    _validate_backup_shape(doc)
    started = time.perf_counter()
    db.rollback()
    db.expire_all()
    restored_tables = 0
    restored_rows = 0
    counts: dict[str, int] = {}
    drop_immutability_guards(engine)
    try:
        with engine.begin() as connection:
            for table in reversed(Base.metadata.sorted_tables):
                connection.execute(table.delete())
            for table in Base.metadata.sorted_tables:
                payload = doc["tables"][table.name]
                rows = [
                    {
                        column.name: _decode_value(row.get(column.name), column)
                        for column in table.columns
                    }
                    for row in payload["rows"]
                ]
                if rows:
                    connection.execute(table.insert(), rows)
                actual_count = int(
                    connection.execute(select(func.count()).select_from(table)).scalar() or 0
                )
                if actual_count != len(rows):
                    raise DomainConflictError(
                        f"表 {table.name} 恢复后的行数校验失败",
                        code="restore_verification_failed",
                        details={
                            "table": table.name,
                            "expected_rows": len(rows),
                            "actual_rows": actual_count,
                        },
                    )
                counts[table.name] = actual_count
                restored_tables += 1
                restored_rows += actual_count
    finally:
        install_immutability_guards(engine)
    db.expire_all()
    duration_ms = int(round((time.perf_counter() - started) * 1000))
    ledger = trial_balance(db)
    payload = {
        "backup_id": backup_id,
        "checksum": doc["file_sha256"],
        "reason": (reason or "manual_restore").strip()[:500],
        "database_backend": doc.get("database_backend"),
        "schema_revision": doc.get("schema_revision"),
        "restored_tables": restored_tables,
        "restored_rows": restored_rows,
        "table_row_counts": counts,
        "ledger_balanced": ledger["balanced"],
        "ledger_entries": ledger["entry_count"],
        "duration_ms": duration_ms,
        "verified": True,
        "local_only": True,
        "cloud_deployed": False,
    }
    record_audit(
        db,
        trace_id=f"trc_{backup_id}",
        action="backup.restored",
        object_type="database_backup",
        object_id=backup_id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload=payload,
    )
    return {
        "backup": backup_dict(doc, path=path),
        **payload,
    }


def run_database_restore_drill(
    db: Session,
    *,
    actor_id: str,
    actor_role: str,
    label: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    backup = create_backup(
        db,
        actor_id=actor_id,
        actor_role=actor_role,
        label=label or "数据库恢复演练自动备份",
    )
    db.commit()
    probe_id = new_id("alt_probe", 10)
    probe = Alert(
        id=probe_id,
        severity="info",
        type="database_restore_drill_probe",
        status="open",
        source="local_drill",
        message="Synthetic probe inserted after backup; it must disappear after restore.",
        evidence_json={"synthetic": True, "backup_id": backup["id"]},
    )
    db.add(probe)
    db.commit()
    if db.get(Alert, probe_id) is None:
        raise DomainConflictError("数据库恢复演练探针写入失败", code="drill_probe_failed")
    restored = restore_backup(
        db,
        backup_id=backup["id"],
        actor_id=actor_id,
        actor_role=actor_role,
        reason="database_restore_drill",
    )
    db.expire_all()
    probe_removed = db.get(Alert, probe_id) is None
    verified = bool(
        restored.get("verified")
        and restored.get("ledger_balanced")
        and probe_removed
        and restored.get("restored_rows") == backup.get("row_count")
    )
    duration_ms = int(round((time.perf_counter() - started) * 1000))
    summary = (
        f"已从备份 {backup['id']} 恢复 {restored['restored_tables']} 张表、"
        f"{restored['restored_rows']} 行；恢复后账本{'平衡' if restored['ledger_balanced'] else '不平衡'}，"
        f"写入探针{'已清除' if probe_removed else '仍存在'}。"
    )
    payload = {
        "drill_type": "database_restore",
        "title": "数据库备份恢复演练",
        "summary": summary,
        "backup_id": backup["id"],
        "checksum": backup["checksum"],
        "probe_id": probe_id,
        "probe_removed": probe_removed,
        "restored_tables": restored["restored_tables"],
        "restored_rows": restored["restored_rows"],
        "ledger_balanced": restored["ledger_balanced"],
        "rows_match_backup": restored["restored_rows"] == backup["row_count"],
        "duration_ms": duration_ms,
        "verified": verified,
        "local_only": True,
        "cloud_deployed": False,
    }
    record_audit(
        db,
        trace_id=f"trc_{backup['id']}",
        action="drill.database_restore",
        object_type="database_restore_drill",
        object_id=backup["id"],
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload=payload,
    )
    return {
        "ok": verified,
        "status": "completed" if verified else "failed",
        "backup": backup,
        "restore": restored,
        "drill": {
            "id": backup["id"],
            "name": payload["title"],
            "title": payload["title"],
            "type": "database_restore",
            "kind": "database_restore",
            "status": "completed" if verified else "failed",
            "result": "verified" if verified else "verification_failed",
            "summary": summary,
            "description": summary,
            "note": summary,
            "detail": summary,
            "completed_at": utc_iso(),
            "created_at": utc_iso(),
            "operator": actor_id,
            "actor": actor_id,
            "duration_ms": duration_ms,
            "evidence": payload,
        },
        **payload,
    }


def run_queue_backlog_drill(
    db: Session,
    *,
    count: int = 8,
    actor_id: str,
    actor_role: str,
) -> dict[str, Any]:
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 50:
        raise DomainValidationError("队列演练任务数必须是 1-50 的整数")
    started = time.perf_counter()
    drill_id = new_id("drill", 10)
    now = utcnow()
    jobs = [
        Job(
            id=new_id("job", 14),
            kind=QUEUE_DRILL_PREFIX,
            payload_json={
                "drill_id": drill_id,
                "synthetic": True,
                "index": index,
                "safety": "local queue-only probe; no financial side effects",
            },
            status="queued",
            attempts=0,
            max_attempts=3,
            run_at=now,
            idempotency_key=f"queue_backlog:{drill_id}:{index}",
        )
        for index in range(count)
    ]
    db.add_all(jobs)
    db.flush()
    drill_key_like = f"queue_backlog:{drill_id}:%"
    queued_before = int(
        db.scalar(select(func.count()).select_from(Job).where(Job.status == "queued")) or 0
    )
    drill_queued_before = int(
        db.scalar(
            select(func.count())
            .select_from(Job)
            .where(Job.status == "queued", Job.idempotency_key.like(drill_key_like))
        )
        or 0
    )
    alert_id = None
    if drill_queued_before >= QUEUE_BACKLOG_ALERT_THRESHOLD:
        alert_id = "alt_" + _sha256(f"queue_backlog:{drill_id}".encode("utf-8"))[:14]
        alert = Alert(
            id=alert_id,
            severity="medium",
            type="queue_backlog",
            status="open",
            source="local_queue_worker",
            message=(
                f"队列积压达到 {drill_queued_before} 条，已触发本地告警；"
                "演练将按有界批次安全排空探针任务。"
            ),
            evidence_json={
                "drill_id": drill_id,
                "queued_before": drill_queued_before,
                "threshold": QUEUE_BACKLOG_ALERT_THRESHOLD,
                "synthetic": True,
            },
        )
        db.add(alert)
        db.flush()
        record_audit(
            db,
            trace_id=f"trc_{drill_id}",
            action="alert.triggered",
            object_type="alert",
            object_id=alert_id,
            actor_type="system",
            actor_id="queue-monitor",
            actor_role="system",
            payload={
                "type": "queue_backlog",
                "severity": "medium",
                "queued_before": drill_queued_before,
                "threshold": QUEUE_BACKLOG_ALERT_THRESHOLD,
            },
        )

    drill_jobs = list(
        db.scalars(
            select(Job)
            .where(Job.idempotency_key.like(drill_key_like), Job.status == "queued")
            .order_by(Job.created_at.asc(), Job.id.asc())
            .limit(count)
        )
    )
    processed = 0
    for job in drill_jobs:
        job.attempts += 1
        job.status = "completed"
        job.last_error = None
        processed += 1
    db.flush()
    drill_queued_after = int(
        db.scalar(
            select(func.count())
            .select_from(Job)
            .where(Job.status == "queued", Job.idempotency_key.like(drill_key_like))
        )
        or 0
    )
    queued_after = int(
        db.scalar(select(func.count()).select_from(Job).where(Job.status == "queued")) or 0
    )
    if alert_id:
        alert = db.get(Alert, alert_id)
        if alert:
            alert.status = "acknowledged"
            alert.acknowledged_by = actor_id
            alert.acknowledged_at = utcnow()
            alert.evidence_json = {
                **(alert.evidence_json or {}),
                "processed": processed,
                "remaining_drill_jobs": drill_queued_after,
                "recovered_at": utc_iso(),
            }
            record_audit(
                db,
                trace_id=f"trc_{drill_id}",
                action="alert.acknowledged",
                object_type="alert",
                object_id=alert_id,
                actor_type="human",
                actor_id=actor_id,
                actor_role=actor_role,
                payload={
                    "type": "queue_backlog",
                    "severity": "medium",
                    "processed": processed,
                    "remaining_drill_jobs": drill_queued_after,
                },
            )
    verified = bool(
        drill_queued_before == count
        and processed == count
        and drill_queued_after == 0
    )
    duration_ms = int(round((time.perf_counter() - started) * 1000))
    summary = (
        f"已写入 {drill_queued_before} 条本地探针任务形成队列积压，"
        f"处理 {processed} 条，探针剩余 {drill_queued_after} 条；"
        f"{'积压告警已触发并确认' if alert_id else '未达到告警阈值'}。"
    )
    payload = {
        "drill_type": "queue_backlog",
        "title": "队列积压处理演练",
        "summary": summary,
        "drill_id": drill_id,
        "job_ids": [job.id for job in jobs],
        "queued_before": queued_before,
        "drill_jobs_queued_before": drill_queued_before,
        "processed": processed,
        "drill_jobs_remaining": drill_queued_after,
        "queued_after": queued_after,
        "alert_id": alert_id,
        "alert_threshold": QUEUE_BACKLOG_ALERT_THRESHOLD,
        "alert_triggered": bool(alert_id),
        "alert_acknowledged": bool(alert_id),
        "duration_ms": duration_ms,
        "verified": verified,
        "synthetic_probe_only": True,
        "financial_side_effects": False,
        "local_only": True,
    }
    record_audit(
        db,
        trace_id=f"trc_{drill_id}",
        action="drill.queue_backlog",
        object_type="queue_backlog_drill",
        object_id=drill_id,
        actor_type="human",
        actor_id=actor_id,
        actor_role=actor_role,
        payload=payload,
    )
    completed_at = utc_iso()
    return {
        "ok": verified,
        "status": "completed" if verified else "failed",
        "drill": {
            "id": drill_id,
            "name": payload["title"],
            "title": payload["title"],
            "type": "queue_backlog",
            "kind": "queue_backlog",
            "status": "completed" if verified else "failed",
            "result": "verified" if verified else "verification_failed",
            "summary": summary,
            "description": summary,
            "note": summary,
            "detail": summary,
            "completed_at": completed_at,
            "created_at": completed_at,
            "operator": actor_id,
            "actor": actor_id,
            "duration_ms": duration_ms,
            "evidence": payload,
        },
        **payload,
    }


def _drill_dict_from_audit(event: AuditEvent) -> dict[str, Any]:
    payload = event.payload_json or {}
    drift_map = {
        "fault.injected": ("故障注入演练", f"注入故障：{payload.get('fault_type') or payload.get('label') or '-'}"),
        "fault.cleared": ("故障恢复演练", f"清除故障：{payload.get('fault_type') or payload.get('label') or '-'}"),
        "release.rolled_back": ("发布回滚演练", f"回滚原因：{payload.get('reason') or 'manual_rollback'}"),
        "drill.database_restore": (
            payload.get("title") or "数据库备份恢复演练",
            payload.get("summary") or "数据库备份恢复演练完成",
        ),
        "drill.queue_backlog": (
            payload.get("title") or "队列积压处理演练",
            payload.get("summary") or "队列积压处理演练完成",
        ),
    }
    default_name, default_summary = drift_map.get(
        event.action,
        (event.action, event.action),
    )
    type_map = {
        "fault.injected": "fault_injection",
        "fault.cleared": "fault_clear",
        "release.rolled_back": "release_rollback",
        "drill.database_restore": "database_restore",
        "drill.queue_backlog": "queue_backlog",
    }
    drill_type = payload.get("drill_type") or type_map.get(
        event.action,
        event.action.replace(".", "_"),
    )
    status = "completed"
    if event.action == "fault.injected":
        status = "injected"
    elif payload.get("verified") is False:
        status = "failed"
    return {
        "id": event.id,
        "audit_id": event.id,
        "event_action": event.action,
        "name": payload.get("title") or default_name,
        "title": payload.get("title") or default_name,
        "type": drill_type,
        "kind": drill_type,
        "status": status,
        "result": "verified" if status == "completed" and payload.get("verified") is True else status,
        "state": status,
        "summary": payload.get("summary") or default_summary,
        "description": payload.get("summary") or default_summary,
        "note": payload.get("summary") or default_summary,
        "detail": payload.get("summary") or default_summary,
        "operator": event.actor_id,
        "actor": event.actor_id,
        "actor_role": event.actor_role,
        "created_at": utc_iso(event.created_at),
        "completed_at": utc_iso(event.created_at) if status == "completed" else None,
        "duration_ms": payload.get("duration_ms", 0),
        "backup_id": payload.get("backup_id"),
        "verified": payload.get("verified"),
        "evidence": payload,
        "local_only": True,
        "cloud_deployed": False,
    }


def drill_records(db: Session, *, limit: int = 50) -> list[dict[str, Any]]:
    actions = [
        "fault.injected",
        "fault.cleared",
        "release.rolled_back",
        "drill.database_restore",
        "drill.queue_backlog",
    ]
    events = list(
        db.scalars(
            select(AuditEvent)
            .where(AuditEvent.action.in_(actions))
            .order_by(AuditEvent.created_at.desc())
            .limit(max(1, min(limit, 200)))
        )
    )
    return [_drill_dict_from_audit(event) for event in events]
