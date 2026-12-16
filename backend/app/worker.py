from __future__ import annotations

import argparse
from datetime import datetime
import json
import logging
import signal
import threading
from typing import Any

from sqlalchemy import select

from .config import get_settings
from .db_init import initialize_database
from .db import SessionLocal
from .domain.billing import retry_subscription
from .domain.errors import DomainError
from .domain.ops import check_release_health, evaluate_threshold_alerts, release_metrics_snapshot
from .domain.reconciliation import run_reconciliation
from .domain.webhooks import process_pending_webhooks
from .models import Job, OutboxEvent, ReconciliationRun, Subscription, utcnow
from .services.audit import lock_for, utc_iso


logger = logging.getLogger("payresolve.worker")


def _process_outbox(db) -> int:
    events = list(
        db.scalars(
            select(OutboxEvent)
            .where(OutboxEvent.status == "pending")
            .order_by(OutboxEvent.created_at.asc())
            .limit(200)
        )
    )
    now = utcnow()
    for event in events:
        event.attempts += 1
        event.status = "published"
        event.published_at = now
        event.last_error = None
    return len(events)


def _process_due_jobs(db, *, now: datetime) -> dict[str, int]:
    counts = {"completed": 0, "dead_letter": 0, "cancelled": 0, "deferred": 0}
    jobs = list(
        db.scalars(
            select(Job)
            .where(Job.status == "queued", Job.run_at <= now)
            .order_by(Job.run_at.asc(), Job.created_at.asc())
            .limit(200)
        )
    )
    for job in jobs:
        if job.kind == "dunning.retry":
            payload = job.payload_json or {}
            subscription = db.get(Subscription, str(payload.get("subscription_id", "")))
            if not subscription or subscription.status != "past_due":
                job.status = "cancelled"
                job.last_error = "subscription_no_longer_past_due"
                counts["cancelled"] += 1
                continue
            subscription_meta = subscription.metadata_json or {}
            if subscription_meta.get("dunning_stopped") or subscription.cancel_at_period_end:
                job.status = "cancelled"
                job.last_error = "subscription_cancelled"
                counts["cancelled"] += 1
                continue
            if subscription.next_retry_at and subscription.next_retry_at > now:
                job.run_at = subscription.next_retry_at
                counts["deferred"] += 1
                continue
            try:
                retry_subscription(
                    db,
                    subscription_id=subscription.id,
                    actor_id="worker",
                    actor_role="system",
                    fault_type=payload.get("fault_type"),
                    as_of=now,
                    exclude_job_id=job.id,
                )
                if job.status == "queued":
                    job.status = "completed"
                    job.attempts += 1
                    job.last_error = None
                    counts["completed"] += 1
                else:
                    counts[job.status if job.status in counts else "completed"] += 1
            except DomainError as exc:
                if job.status != "queued":
                    counts[job.status if job.status in counts else "cancelled"] += 1
                    continue
                job.attempts += 1
                job.last_error = f"{exc.code}: {exc.message}"
                if job.attempts >= job.max_attempts or exc.code in {
                    "approval_invalid",
                    "invalid_state_transition",
                }:
                    job.status = "dead_letter"
                    counts["dead_letter"] += 1
                elif subscription.next_retry_at:
                    job.run_at = subscription.next_retry_at
                    counts["deferred"] += 1
                else:
                    job.status = "dead_letter"
                    counts["dead_letter"] += 1
            continue
        if job.kind == "dunning.payment_method_update":
            job.attempts += 1
            job.status = "completed"
            job.last_error = None
            counts["completed"] += 1
            continue
        if job.kind in {
            "reconciliation.compensation",
            "dispute.simulated_submission",
            "drill.queue_probe",
        }:
            if job.status == "queued":
                job.attempts += 1
                job.status = "completed"
                job.last_error = None
                counts["completed"] += 1
    return counts


def _run_daily_reconciliation(db, *, now: datetime) -> str:
    settings = get_settings()
    if not settings.auto_reconcile_enabled:
        return "disabled"
    latest = db.scalar(
        select(ReconciliationRun).order_by(ReconciliationRun.created_at.desc()).limit(1)
    )
    if latest and latest.created_at.date() == now.date():
        return "already_completed_today"
    run = run_reconciliation(
        db,
        trigger="scheduled_daily",
        actor_id="worker",
        actor_role="system",
    )
    return run.id


def run_worker_cycle(db, *, now: datetime | None = None) -> dict[str, Any]:
    current = now or utcnow()
    webhook_results = process_pending_webhooks(db)
    job_counts = _process_due_jobs(db, now=current)
    outbox_count = _process_outbox(db)
    snapshot = release_metrics_snapshot(db)
    release_events = check_release_health(db, snapshot=snapshot)
    threshold_alerts = evaluate_threshold_alerts(db, now=current, snapshot=snapshot)
    reconciliation = _run_daily_reconciliation(db, now=current)
    return {
        "ok": True,
        "at": utc_iso(current),
        "webhooks_processed": len(webhook_results),
        "jobs": job_counts,
        "outbox_published": outbox_count,
        "release_auto_rollbacks": release_events,
        "release_auto_rollback_count": len(release_events),
        "threshold_alerts": threshold_alerts,
        "threshold_alert_count": len(threshold_alerts),
        "reconciliation": reconciliation,
    }


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        force=True,
    )


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="PayResolve durable local worker.")
    parser.add_argument("--once", action="store_true", help="Run one processing cycle and exit.")
    parser.add_argument(
        "--poll-seconds",
        type=float,
        default=settings.worker_poll_seconds,
        help="Idle delay between cycles.",
    )
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)
    initialize_database(seed=False, reconcile=False)
    _configure_logging(args.log_level)
    logger.info(
        json.dumps(
            {
                "event": "worker.start",
                "queue_mode": settings.queue_mode,
                "durable_backend": "database",
                "poll_seconds": args.poll_seconds,
            },
            ensure_ascii=False,
        )
    )
    stop_event = threading.Event()

    def _request_stop(signum, _frame):
        logger.info(json.dumps({"event": "worker.signal", "signal": signum}))
        stop_event.set()

    for signal_name in ("SIGINT", "SIGTERM"):
        signal_value = getattr(signal, signal_name, None)
        if signal_value is not None:
            signal.signal(signal_value, _request_stop)

    cycles = 0
    while not stop_event.is_set():
        try:
            with lock_for("worker:cycle"):
                with SessionLocal() as db:
                    result = run_worker_cycle(db)
                    db.commit()
            cycles += 1
            logger.info(json.dumps({"event": "worker.cycle", **result}, ensure_ascii=False))
        except Exception as exc:  # pragma: no cover - operational boundary
            logger.exception("worker cycle failed: %s", exc)
        if args.once or settings.worker_once:
            break
        stop_event.wait(max(0.1, float(args.poll_seconds)))
    logger.info(json.dumps({"event": "worker.stop", "cycles": cycles}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
