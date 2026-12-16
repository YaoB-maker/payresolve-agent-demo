"""Verify PostgreSQL append-only triggers and cross-process refund locking.

The script is intentionally self-contained: it creates its own probe rows in a
temporary PostgreSQL database, installs the same triggers used by the app, and
then proves that UPDATE/DELETE are rejected and that two processes cannot
reserve more refundable amount than a payment holds.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
ARTIFACTS = ROOT / "artifacts" / "postgres"
WORKER_SOURCE = '''"""Child process used by postgres_immutability_probe.py."""

from __future__ import annotations

import json
import sys
import time

sys.path.insert(0, sys.argv[3])

from app.db import SessionLocal
from app.domain.refunds import create_refund


index = sys.argv[1]
start_at = float(sys.argv[2])
while time.time() < start_at:
    time.sleep(0.002)

with SessionLocal() as db:
    try:
        refund, replay = create_refund(
            db,
            payment_id="pay_concurrent_probe",
            amount_minor=6000,
            currency="USD",
            reason=f"process {index}",
            idempotency_key=f"proc-refund-{index}",
            actor_id="probe",
            actor_role="system",
        )
        db.commit()
        print(json.dumps({"result": "ok", "id": refund.id, "replay": replay}))
    except Exception as exc:  # noqa: BLE001 - child reports driver error text
        db.rollback()
        print(json.dumps({"result": type(exc).__name__, "detail": str(exc).splitlines()[0][:120]}))
'''


def _configure(database_url: str) -> None:
    os.environ["DATABASE_URL"] = database_url
    os.environ["AUTO_SEED"] = "false"
    os.environ["DEMO_MODEL"] = "script"
    os.environ["ENABLE_REAL_MODEL"] = "false"
    os.environ["AGNES_API_KEY"] = ""
    os.environ["AGNES_KEY_FILE"] = ""
    os.environ["PAYMENT_MODE"] = "local_simulator"
    os.environ["QUEUE_MODE"] = "inline"
    os.environ["PROVIDER_CREDENTIALS_JSON"] = "{}"
    os.environ["SESSION_SECRET"] = "postgres-probe-session"
    os.environ["WEBHOOK_SECRET"] = "postgres-probe-webhook"
    os.environ["AGENT_STATE_FILE"] = str(ARTIFACTS / "agent_state.json")
    os.environ["BACKUP_DIR"] = str(ARTIFACTS / "backups")
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))


def _probe_triggers() -> dict:
    from sqlalchemy import text

    from app.db import engine, init_db, install_immutability_guards

    init_db()
    guards = install_immutability_guards(engine)
    probe_id = f"le_probe_{int(time.time() * 1000)}"
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO ledger_entries (id, voucher_id, account, side, amount_minor, "
                "currency, entry_type, reference_type, reference_id, memo, created_at) "
                "VALUES (:id,'vch_probe','probe','debit',1,'USD','capture',"
                "'payment','pay_probe','probe', now())"
            )
            ,
            {"id": probe_id},
        )
    outcomes = {}
    for operation, sql in (
        ("update", "UPDATE ledger_entries SET amount_minor=2 WHERE id=:id"),
        ("delete", "DELETE FROM ledger_entries WHERE id=:id"),
    ):
        try:
            with engine.begin() as conn:
                conn.execute(text(sql), {"id": probe_id})
            outcomes[operation] = "UNEXPECTED_ALLOWED"
        except Exception as exc:  # noqa: BLE001 - probe records driver error text
            outcomes[operation] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}"
    with engine.begin() as conn:
        outcomes["row_count"] = conn.execute(
            text("SELECT count(*) FROM ledger_entries WHERE id=:id"), {"id": probe_id}
        ).scalar_one()
        outcomes["trigger_count"] = conn.execute(
            text(
                "SELECT count(*) FROM pg_trigger "
                "WHERE tgname LIKE 'trg_ledger_entries_no_%'"
            )
        ).scalar_one()
    outcomes["guards"] = guards
    return outcomes


def _probe_concurrency(worker: Path) -> dict:
    import datetime

    from sqlalchemy import text

    from app.db import SessionLocal
    from app.models import Payment

    with SessionLocal() as db:
        db.execute(text("DELETE FROM refunds WHERE payment_id='pay_concurrent_probe'"))
        db.execute(text("DELETE FROM payments WHERE id='pay_concurrent_probe'"))
        db.add(
            Payment(
                id="pay_concurrent_probe",
                order_id="ord_probe",
                invoice_id=None,
                subscription_id=None,
                customer_id="cus_probe",
                provider="local_simulator",
                provider_payment_id="pi_probe",
                amount_minor=10000,
                currency="USD",
                status="succeeded",
                captured_at=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
                failure_code=None,
                failure_kind=None,
                idempotency_key="idem_pay_concurrent_probe",
                metadata_json={},
            )
        )
        db.commit()

    worker.write_text(WORKER_SOURCE, encoding="utf-8")
    start_at = time.time() + 2.0
    processes = [
        subprocess.Popen(
            [sys.executable, str(worker), str(index), str(start_at), str(BACKEND)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        for index in range(2)
    ]
    outputs = [process.communicate(timeout=90)[0].strip() for process in processes]
    with SessionLocal() as db:
        count = db.execute(
            text("SELECT count(*) FROM refunds WHERE payment_id='pay_concurrent_probe'")
        ).scalar_one()
        reserved = db.execute(
            text(
                "SELECT COALESCE(SUM(amount_minor),0) FROM refunds "
                "WHERE payment_id='pay_concurrent_probe'"
            )
        ).scalar_one()
    return {
        "workers": [line for line in outputs if line],
        "refund_count": count,
        "reserved_minor": reserved,
        "payment_amount_minor": 10000,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--concurrency", action="store_true")
    args = parser.parse_args()

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    _configure(args.database_url)
    result: dict = {"database_url_kind": args.database_url.split(":", 1)[0]}
    result["triggers"] = _probe_triggers()
    if args.concurrency:
        result["concurrency"] = _probe_concurrency(ARTIFACTS / "_worker.py")

    passed = (
        result["triggers"]["row_count"] == 1
        and result["triggers"]["update"].startswith("ProgrammingError")
        and result["triggers"]["delete"].startswith("ProgrammingError")
    )
    if args.concurrency:
        concurrency = result["concurrency"]
        passed = (
            passed
            and concurrency["refund_count"] == 1
            and concurrency["reserved_minor"] <= concurrency["payment_amount_minor"]
        )
    result["passed"] = passed
    output = ARTIFACTS / "probe-result.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "passed": passed,
                "trigger_update": result["triggers"]["update"][:60],
                "trigger_delete": result["triggers"]["delete"][:60],
                "row_count": result["triggers"]["row_count"],
                "concurrency": result.get("concurrency", {}),
                "result_file": str(output),
            },
            ensure_ascii=True,
            indent=2,
        )
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
