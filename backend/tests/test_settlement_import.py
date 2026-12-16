from __future__ import annotations

from sqlalchemy import func, select

from app.models import LedgerEntry, SettlementBatch


def _import(client, headers, batches, *, source: str = "pytest_import"):
    return client.post(
        "/api/settlements/import",
        headers=headers,
        json={"batches": batches, "source": source},
    )


def test_settlement_import_derives_amounts_and_is_idempotent(client, db, login_as):
    finance = login_as("risk")
    ledger_before = db.scalar(select(func.count()).select_from(LedgerEntry))
    batches = [
        {
            "reference": "stl_ref_test_half_up",
            "original_currency": "USD",
            "settlement_currency": "EUR",
            "report_currency": "USD",
            "gross_original_minor": 101,
            "fee_minor": 1,
            "fx_rate": 0.5,
            "payment_id": "pay_ecom_2",
            "acquiring_id": "acq_ecom_eu",
        },
        {
            "reference": "stl_ref_test_same_currency",
            "original_currency": "USD",
            "settlement_currency": "USD",
            "gross_original_minor": 12000,
            "fee_minor": 600,
            "payment_id": "pay_A",
            "acquiring_id": "acq_saas_us",
        },
    ]

    response = _import(client, finance, batches)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["imported_count"] == 2
    assert payload["replayed_count"] == 0
    assert payload["ledger_mutated"] is False
    items = {item["reference"]: item for item in payload["items"]}

    cross_currency = items["stl_ref_test_half_up"]
    assert cross_currency["gross_original_minor"] == 101
    assert cross_currency["gross_minor"] == 51
    assert cross_currency["fee_minor"] == 1
    assert cross_currency["net_minor"] == 50
    assert cross_currency["fx_rate"] == 0.5
    assert cross_currency["fx_direction"] == "USD_TO_EUR"
    assert cross_currency["report_currency"] == "USD"
    assert cross_currency["payment_id"] == "pay_ecom_2"
    assert cross_currency["acquiring_id"] == "acq_ecom_eu"
    assert "round_half_up(101 * 0.5) = 51" in cross_currency["calculation"]
    assert cross_currency["status"] == "matched"
    assert cross_currency["imported"] is True
    assert cross_currency["idempotent_replay"] is False

    same_currency = items["stl_ref_test_same_currency"]
    assert same_currency["gross_minor"] == 12000
    assert same_currency["fee_minor"] == 600
    assert same_currency["net_minor"] == 11400
    assert same_currency["fx_rate"] == 1.0
    assert same_currency["fx_direction"] == "same_currency"
    assert same_currency["payment_id"] == "pay_A"
    assert same_currency["acquiring_id"] == "acq_saas_us"
    assert same_currency["status"] == "matched"

    batch_count = db.scalar(select(func.count()).select_from(SettlementBatch))
    ledger_after_import = db.scalar(select(func.count()).select_from(LedgerEntry))
    assert ledger_after_import == ledger_before

    replay = _import(client, finance, batches)
    assert replay.status_code == 200, replay.text
    replay_payload = replay.json()
    assert replay_payload["imported_count"] == 0
    assert replay_payload["replayed_count"] == 2
    assert all(item["idempotent_replay"] is True for item in replay_payload["items"])
    assert {item["id"] for item in replay_payload["items"]} == {
        cross_currency["id"],
        same_currency["id"],
    }
    assert db.scalar(select(func.count()).select_from(SettlementBatch)) == batch_count

    conflict = _import(
        client,
        finance,
        [
            {
                **batches[0],
                "fee_minor": 2,
            }
        ],
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "settlement_reference_conflict"

    in_file_conflict = _import(
        client,
        finance,
        [
            {
                **batches[0],
                "reference": "stl_ref_test_in_file_conflict",
            },
            {
                **batches[0],
                "reference": "stl_ref_test_in_file_conflict",
                "fee_minor": 3,
            },
        ],
    )
    assert in_file_conflict.status_code == 409, in_file_conflict.text
    assert in_file_conflict.json()["code"] == "settlement_reference_conflict"
    assert db.scalar(select(func.count()).select_from(SettlementBatch)) == batch_count


def test_settlement_import_validation_errors(client, db, login_as):
    finance = login_as("risk")
    base = {
        "original_currency": "USD",
        "settlement_currency": "USD",
        "gross_original_minor": 100,
        "fee_minor": 10,
        "payment_id": "pay_A",
        "acquiring_id": "acq_saas_us",
    }
    cases = [
        (
            "net_minor",
            {
                **base,
                "settlement_currency": "EUR",
                "fx_rate": 0.5,
                "gross_minor": 50,
                "net_minor": 39,
            },
            "settlement_net_mismatch",
        ),
        (
            "fx_gross_minor",
            {
                **base,
                "settlement_currency": "EUR",
                "fx_rate": 0.5,
                "gross_minor": 49,
            },
            "settlement_fx_gross_mismatch",
        ),
        (
            "fx_missing",
            {
                **base,
                "settlement_currency": "EUR",
            },
            "settlement_fx_rate_missing",
        ),
        (
            "acquiring_missing",
            {
                **base,
                "acquiring_id": "acq_does_not_exist",
            },
            "settlement_acquiring_not_found",
        ),
        (
            "payment_currency",
            {
                **base,
                "original_currency": "EUR",
                "settlement_currency": "EUR",
            },
            "settlement_payment_currency_mismatch",
        ),
    ]
    for reference, payload, expected_code in cases:
        response = _import(
            client,
            finance,
            [{"reference": f"stl_ref_invalid_{reference}", **payload}],
        )
        assert response.status_code == 422, (reference, response.text)
        assert response.json()["code"] == expected_code, (reference, response.json())

    assert db.scalar(select(func.count()).select_from(SettlementBatch)) == 4


def test_settlement_csv_import_and_idempotent_replay(client, db, login_as):
    finance = login_as("risk")
    content = (
        "reference,original_currency,settlement_currency,report_currency,"
        "gross_original_minor,fee_minor,fx_rate,payment_id,acquiring_id\n"
        "stl_ref_csv_import,USD,EUR,USD,18500,200,0.92,pay_ecom_2,acq_ecom_eu\n"
    )

    first = client.post(
        "/api/settlements/import/csv",
        headers=finance,
        files={"file": ("channel-settlement.csv", content.encode("utf-8-sig"), "text/csv")},
    )
    assert first.status_code == 200, first.text
    payload = first.json()
    assert payload["imported_count"] == 1
    assert payload["replayed_count"] == 0
    assert payload["source"] == "csv:channel-settlement.csv"
    item = payload["items"][0]
    assert item["reference"] == "stl_ref_csv_import"
    assert item["gross_original_minor"] == 18500
    assert item["gross_minor"] == 17020
    assert item["fee_minor"] == 200
    assert item["net_minor"] == 16820
    assert item["fx_rate"] == 0.92
    assert item["fx_direction"] == "USD_TO_EUR"
    assert item["report_currency"] == "USD"
    assert item["payment_id"] == "pay_ecom_2"
    assert item["acquiring_id"] == "acq_ecom_eu"
    assert item["source"] == "csv:channel-settlement.csv"

    replay = client.post(
        "/api/settlements/import/csv",
        headers=finance,
        files={"file": ("channel-settlement-replay.csv", content.encode("utf-8-sig"), "text/csv")},
    )
    assert replay.status_code == 200, replay.text
    replay_payload = replay.json()
    assert replay_payload["imported_count"] == 0
    assert replay_payload["replayed_count"] == 1
    assert replay_payload["items"][0]["id"] == item["id"]
    assert replay_payload["items"][0]["idempotent_replay"] is True


def test_imported_mismatch_feeds_reconciliation_without_mutating_ledger(
    client,
    db,
    login_as,
):
    finance = login_as("risk")
    ledger_before = db.scalar(select(func.count()).select_from(LedgerEntry))
    imported = _import(
        client,
        finance,
        [
            {
                "reference": "stl_ref_reconcile_link",
                "original_currency": "USD",
                "settlement_currency": "EUR",
                "report_currency": "USD",
                "gross_original_minor": 10000,
                "gross_minor": 9200,
                "fee_minor": 100,
                "net_minor": 9100,
                "reported_fee_minor": 150,
                "reported_gross_minor": 9200,
                "actual_net_minor": 9050,
                "fx_rate": 0.92,
                "fx_effective_at": "2026-12-14T00:00:00Z",
                "payment_id": "pay_ecom_2",
                "acquiring_id": "acq_ecom_eu",
            }
        ],
    )
    assert imported.status_code == 200, imported.text
    batch = imported.json()["items"][0]
    assert batch["status"] == "mismatched"
    assert db.scalar(select(func.count()).select_from(LedgerEntry)) == ledger_before

    run_response = client.post("/api/reconciliation/run", headers=finance)
    assert run_response.status_code == 200, run_response.text
    run = run_response.json()["run"]
    assert run["summary"]["ledger_mutated"] is False
    assert run["summary"]["imported_settlement_batch_count"] >= 1
    assert "rounding" in run["summary"]["scope"]

    issues_response = client.get(
        "/api/reconciliation/issues",
        headers=finance,
        params={"run_id": run["id"]},
    )
    assert issues_response.status_code == 200, issues_response.text
    import_issues = [
        item
        for item in issues_response.json()["items"]
        if item["reference_id"] == batch["id"]
    ]
    assert [item["issue_type"] for item in import_issues] == ["fee_deviation"]
    issue = import_issues[0]
    assert issue["reference_type"] == "settlement_batch"
    assert issue["expected"]["reference"] == "stl_ref_reconcile_link"
    assert issue["expected"]["payment_id"] == "pay_ecom_2"
    assert issue["expected"]["acquiring_id"] == "acq_ecom_eu"
    assert issue["actual"]["payment_id"] == "pay_ecom_2"
    assert issue["actual"]["acquiring_id"] == "acq_ecom_eu"
    assert issue["expected"]["fee_minor"] == 100
    assert issue["actual"]["fee_minor"] == 150
    assert issue["difference_minor"] == -50
    assert issue["status"] == "open"
    assert db.scalar(select(func.count()).select_from(LedgerEntry)) == ledger_before
