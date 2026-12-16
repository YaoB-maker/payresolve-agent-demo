from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.db import SessionLocal
from app.domain.cases import start_scenario
from app.domain.disputes import open_dispute_from_webhook
from app.domain.ledger import trial_balance
from app.models import CaseMessage, Dispute, Job, LedgerEntry, Payment, Policy
from app.services.audit import contains_sensitive_payment_data, sanitize_payload
from app.worker import run_worker_cycle


def _naive(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


def test_sensitive_payment_data_is_redacted_and_rejected(client, db, login_as):
    sanitized = sanitize_payload(
        {
            "payment_token": "tok_live_secret",
            "access_token": "access-secret",
            "client_secret": "client-secret",
            "cardNumber": "4242 4242 4242 4242",
            "cvv": "123",
            "nested": {
                "authorization": "Bearer secret",
                "note": (
                    "PAN 4242 4242 4242 4242 CVV 123 OTP 123456 "
                    "3DS password: hunter2"
                ),
            },
        }
    )
    assert sanitized["payment_token"] == "[REDACTED]"
    assert sanitized["access_token"] == "[REDACTED]"
    assert sanitized["client_secret"] == "[REDACTED]"
    assert sanitized["cardNumber"] == "[REDACTED]"
    assert sanitized["cvv"] == "[REDACTED]"
    assert sanitized["nested"]["authorization"] == "[REDACTED]"
    note = sanitized["nested"]["note"]
    assert "[REDACTED_PAN]" in note
    assert "123456" not in note
    assert "hunter2" not in note
    assert "CVV 123" not in note

    assert contains_sensitive_payment_data("3DS: timeout returned by issuer") == []
    assert contains_sensitive_payment_data("3DS password: hunter2") == ["three_ds_password"]
    assert contains_sensitive_payment_data("OTP is 654321") == ["otp"]
    assert contains_sensitive_payment_data("CVV: 123") == ["cvv"]
    assert contains_sensitive_payment_data("card 4242 4242 4242 4242") == ["pan"]

    operator = login_as("operator")
    started = client.post(
        "/api/scenarios/saas_duplicate_charge/start",
        headers=operator,
        json={},
    )
    assert started.status_code == 200, started.text
    case = started.json()
    assert "payment_token" not in case["customer"]
    assert "tok_demo_us_visa_4242" not in json.dumps(case, ensure_ascii=False)

    before_messages = int(
        db.scalar(
            select(func.count())
            .select_from(CaseMessage)
            .where(CaseMessage.case_id == case["id"])
        )
        or 0
    )
    rejected = client.post(
        f"/api/cases/{case['id']}/messages",
        headers=operator,
        json={"content": "My card is 4242 4242 4242 4242 and CVV 123"},
    )
    assert rejected.status_code == 422
    assert rejected.json()["code"] == "sensitive_payment_data_forbidden"
    assert "pan" in rejected.json()["details"]["categories"]
    assert "cvv" in rejected.json()["details"]["categories"]

    after_reject = int(
        db.scalar(
            select(func.count())
            .select_from(CaseMessage)
            .where(CaseMessage.case_id == case["id"])
        )
        or 0
    )
    assert after_reject == before_messages

    accepted = client.post(
        f"/api/cases/{case['id']}/messages",
        headers=operator,
        json={"content": "The customer says 3DS: timeout was shown once."},
    )
    assert accepted.status_code == 200, accepted.text


def test_dispute_review_gate_linked_evidence_policy_priority_and_outcome(client, db, login_as):
    operator = login_as("operator")
    risk = login_as("risk")
    ecom = client.post(
        "/api/scenarios/ecommerce_partial_refund_chargeback/start",
        headers=operator,
        json={},
    )
    assert ecom.status_code == 200, ecom.text
    ecom_case = ecom.json()
    dispute_id = ecom_case["dispute"]["id"]
    linked = db.get(Dispute, dispute_id)
    assert linked is not None
    assert linked.metadata_json["case_id"] == ecom_case["id"]

    fintech = client.post(
        "/api/scenarios/fintech_high_risk_review/start",
        headers=operator,
        json={},
    )
    assert fintech.status_code == 200
    fintech_case_id = fintech.json()["id"]

    db.add(
        Policy(
            id="pol_dis_008_v99",
            doc_id="POL-DIS-008",
            version="v9.9",
            title="Chargeback lifecycle test policy",
            category="dispute",
            region="*",
            channel="*",
            currency="*",
            effective_from=datetime(2026, 1, 1),
            effective_to=None,
            status="published",
            sections_json=[
                {
                    "section_id": "9.1",
                    "title": "Test policy section",
                    "text": "VERSION_V99_POLICY_TEXT_FOR_DISPUTE_REVIEW",
                }
            ],
            content="VERSION_V99_POLICY_TEXT_FOR_DISPUTE_REVIEW",
            embedding=[],
        )
    )
    db.commit()

    drafted = client.post(
        f"/api/disputes/{dispute_id}/draft",
        headers=operator,
        json={"tone": "formal"},
    )
    assert drafted.status_code == 200, drafted.text
    detail = drafted.json()["dispute"]
    assert detail["status"] == "draft_ready"
    assert ecom_case["id"] in detail["evidence_draft"]
    assert fintech_case_id not in detail["evidence_draft"]
    assert "VERSION_V99_POLICY_TEXT_FOR_DISPUTE_REVIEW" in detail["evidence_draft"]
    assert detail["metadata"]["policy_version"] == "v9.9"
    assert detail["metadata"]["case_id"] == ecom_case["id"]
    assert len(detail["metadata"]["draft_hash"]) == 64
    assert len(detail["metadata"]["evidence_hash"]) == 64

    blocked_empty = client.post(
        f"/api/disputes/{dispute_id}/submit",
        headers=operator,
        json={},
    )
    assert blocked_empty.status_code == 409
    assert blocked_empty.json()["code"] == "dispute_review_required"
    blocked_false = client.post(
        f"/api/disputes/{dispute_id}/submit",
        headers=operator,
        json={"reviewed": False, "note": "not reviewed"},
    )
    assert blocked_false.status_code == 409
    assert blocked_false.json()["code"] == "dispute_review_required"

    premature = client.post(
        f"/api/disputes/{dispute_id}/outcome",
        headers=risk,
        json={"outcome": "won", "note": "premature"},
    )
    assert premature.status_code == 409
    assert premature.json()["code"] == "invalid_state_transition"

    submitted = client.post(
        f"/api/disputes/{dispute_id}/submit",
        headers=operator,
        json={"reviewed": True, "note": "已人工核对证据快照与英文草稿"},
    )
    assert submitted.status_code == 200, submitted.text
    submitted_detail = submitted.json()["dispute"]
    assert submitted_detail["status"] == "submitted"
    assert submitted_detail["metadata"]["reviewed"] is True
    assert submitted_detail["metadata"]["reviewed_by"] == "usr_operator"
    lifecycle_statuses = [item.get("status") for item in submitted_detail["lifecycle"]]
    assert "reviewed" in lifecycle_statuses
    assert "submitted" in lifecycle_statuses

    outcome = client.post(
        f"/api/disputes/{dispute_id}/outcome",
        headers=risk,
        json={"outcome": "won", "note": "模拟胜诉，恢复暂挂"},
    )
    assert outcome.status_code == 200, outcome.text
    assert outcome.json()["dispute"]["status"] == "won"
    assert outcome.json()["voucher_id"]
    assert trial_balance(db)["balanced"] is True

    audit = client.get(
        f"/api/audit?action=dispute.review_recorded&limit=20",
        headers=operator,
    )
    assert audit.status_code == 200
    assert any(item["object_id"] == dispute_id for item in audit.json()["items"])


def test_unlinked_dispute_never_borrows_another_cases_evidence(db):
    ecom_case = start_scenario(
        db,
        scenario_key="ecommerce_partial_refund_chargeback",
        actor_id="usr_operator",
        actor_role="operator",
    )
    payment = db.get(Payment, "pay_A")
    assert payment is not None
    dispute = open_dispute_from_webhook(
        db,
        payment=payment,
        provider_dispute_id="dp_unlinked_contract_1",
        amount_minor=12000,
        currency="USD",
        reason_code="fraudulent",
        event_id="evt_unlinked_dispute_1",
    )
    assert dispute.metadata_json.get("case_id") is None
    from app.domain.disputes import draft_dispute_evidence

    drafted = draft_dispute_evidence(
        db,
        dispute_id=dispute.id,
        tone="concise",
        actor_id="usr_operator",
        actor_role="operator",
    )
    assert drafted.metadata_json["case_id"] is None
    assert ecom_case.id not in (drafted.evidence_draft or "")
    assert "No unrelated case evidence was substituted" in (drafted.evidence_draft or "")
    assert trial_balance(db)["balanced"] is True


def test_zero_tax_invoice_history_and_dunning_worker_success(client, login_as):
    operator = login_as("operator")
    taxes = client.get("/api/taxes", headers=operator)
    assert taxes.status_code == 200
    payload = taxes.json()
    zero_tax_main = next(
        item for item in payload["tax_lines"] if item["invoice_id"] == "inv_demo_1042"
    )
    assert zero_tax_main["tax_minor"] == 0
    assert zero_tax_main["rate_bps"] == 0
    assert payload["summary"]["tax_line_count"] >= 1

    t0 = datetime(2027, 12, 1, 12, 0, 0)
    renewed = client.post(
        "/api/subscriptions/sub_daniel/renew",
        headers=operator,
        json={"fault_type": "temporary_decline", "as_of": t0.isoformat()},
    )
    assert renewed.status_code == 200, renewed.text
    body = renewed.json()
    assert body["retry_scheduled"] is True
    assert body["payment"]["status"] == "failed"
    assert _naive(body["subscription"]["next_retry_at"]) == t0 + timedelta(hours=24)
    assert body["subscription"]["dunning"]["backoff_hours"] == [24, 48]
    assert body["subscription"]["dunning"]["max_attempts"] == 3

    jobs = client.get("/api/jobs", headers=operator).json()["items"]
    queued = [job for job in jobs if job["kind"] == "dunning.retry" and job["status"] == "queued"]
    assert len(queued) == 1
    assert _naive(queued[0]["run_at"]) == t0 + timedelta(hours=24)
    job_id = queued[0]["id"]
    payment_count = len(client.get("/api/payments", headers=operator).json()["items"])

    with SessionLocal() as worker_db:
        too_early = run_worker_cycle(worker_db, now=t0 + timedelta(hours=23))
        worker_db.commit()
    assert too_early["jobs"]["completed"] == 0
    early_job = next(
        item
        for item in client.get("/api/jobs", headers=operator).json()["items"]
        if item["id"] == job_id
    )
    assert early_job["status"] == "queued"
    assert len(client.get("/api/payments", headers=operator).json()["items"]) == payment_count

    with SessionLocal() as worker_db:
        recovered = run_worker_cycle(worker_db, now=t0 + timedelta(hours=25))
        worker_db.commit()
    assert recovered["jobs"]["completed"] == 1
    job = client.get("/api/jobs", headers=operator).json()["items"]
    processed = next(item for item in job if item["id"] == job_id)
    assert processed["status"] == "completed"
    subscription = client.get(
        "/api/subscriptions/sub_daniel",
        headers=operator,
    ).json()["subscription"]
    assert subscription["status"] == "active"
    assert subscription["next_retry_at"] is None
    assert subscription["dunning"]["stopped"] is True
    assert len(client.get("/api/payments", headers=operator).json()["items"]) == payment_count + 1
    assert client.get("/api/ledger", headers=operator).json()["balanced"] is True


def test_dunning_exhaustion_uses_24h_48h_backoff(client, db, login_as):
    operator = login_as("operator")
    t0 = datetime(2027, 12, 1, 12, 0, 0)
    initial = client.post(
        "/api/subscriptions/sub_daniel/renew",
        headers=operator,
        json={"fault_type": "temporary_decline", "as_of": t0.isoformat()},
    )
    assert initial.status_code == 200, initial.text

    first_retry_time = t0 + timedelta(hours=24)
    first_retry = client.post(
        "/api/subscriptions/sub_daniel/retry",
        headers=operator,
        json={"fault_type": "temporary_decline", "as_of": first_retry_time.isoformat()},
    )
    assert first_retry.status_code == 200, first_retry.text
    assert first_retry.json()["retry_scheduled"] is True
    assert first_retry.json()["dunning_exhausted"] is False
    assert _naive(first_retry.json()["next_retry_at"]) == t0 + timedelta(hours=72)

    second_retry_time = t0 + timedelta(hours=72)
    second_retry = client.post(
        "/api/subscriptions/sub_daniel/retry",
        headers=operator,
        json={"fault_type": "temporary_error", "as_of": second_retry_time.isoformat()},
    )
    assert second_retry.status_code == 200, second_retry.text
    assert second_retry.json()["retry_scheduled"] is False
    assert second_retry.json()["dunning_exhausted"] is True
    subscription = second_retry.json()["subscription"]
    assert subscription["status"] == "past_due"
    assert subscription["next_retry_at"] is None
    assert subscription["dunning"]["stopped"] is True
    assert subscription["dunning"]["exhausted"] is True
    assert subscription["metadata"]["manual_queue_reason"] == "dunning_exhausted"

    jobs = list(
        db.scalars(
            select(Job).where(
                Job.kind == "dunning.retry",
                Job.status == "queued",
            )
        )
    )
    assert jobs == []
    attempts = [
        item
        for item in db.scalars(
            select(Payment)
            .where(Payment.subscription_id == "sub_daniel")
            .order_by(Payment.created_at.asc())
        )
        if (item.metadata_json or {}).get("source")
        in {"subscription_renewal", "dunning_retry"}
    ]
    assert [item.metadata_json["attempt"] for item in attempts] == [1, 2, 3]

    ledger_before = int(db.scalar(select(func.count()).select_from(LedgerEntry)) or 0)
    with SessionLocal() as worker_db:
        after_exhaustion = run_worker_cycle(
            worker_db,
            now=t0 + timedelta(days=10),
        )
        worker_db.commit()
    assert after_exhaustion["jobs"]["completed"] == 0
    db.expire_all()
    assert int(db.scalar(select(func.count()).select_from(LedgerEntry)) or 0) == ledger_before


def test_dunning_cancellation_stops_queued_jobs(client, db, login_as):
    operator = login_as("operator")
    t0 = datetime(2027, 12, 1, 12, 0, 0)
    initial = client.post(
        "/api/subscriptions/sub_daniel/renew",
        headers=operator,
        json={"fault_type": "temporary_decline", "as_of": t0.isoformat()},
    )
    assert initial.status_code == 200, initial.text
    queued_before_cancel = list(
        db.scalars(
            select(Job).where(
                Job.kind == "dunning.retry",
                Job.status == "queued",
            )
        )
    )
    assert len(queued_before_cancel) == 1
    cancel = client.post(
        "/api/subscriptions/sub_daniel/cancel",
        headers=operator,
        json={"immediate": False, "reason": "customer_cancelled_during_dunning"},
    )
    assert cancel.status_code == 200, cancel.text
    assert cancel.json()["cancelled_dunning_jobs"] == 1
    cancelled_job = db.get(Job, queued_before_cancel[0].id)
    db.refresh(cancelled_job)
    assert cancelled_job.status == "cancelled"
    assert cancelled_job.last_error == "subscription_cancelled"

    payments_before_worker = int(
        db.scalar(select(func.count()).select_from(Payment)) or 0
    )
    with SessionLocal() as worker_db:
        cancelled_worker = run_worker_cycle(
            worker_db,
            now=t0 + timedelta(hours=48),
        )
        worker_db.commit()
    assert cancelled_worker["jobs"]["completed"] == 0
    db.expire_all()
    assert int(db.scalar(select(func.count()).select_from(Payment)) or 0) == payments_before_worker
