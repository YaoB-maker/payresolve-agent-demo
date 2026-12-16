from __future__ import annotations

from sqlalchemy import func, select

from app.models import Case, Payment


def test_first_scenario_reset_creates_clean_dataset_even_without_prior_case(client, db, login_as):
    operator = login_as("operator")
    assert int(db.scalar(select(func.count()).select_from(Case)) or 0) == 0

    polluted = db.get(Payment, "pay_maria_3ds")
    assert polluted is not None
    polluted.status = "succeeded"
    polluted.failure_code = "mutated_before_reset"
    db.commit()

    response = client.post(
        "/api/scenarios/saas_renewal_3ds/start",
        headers=operator,
        json={"reset": True},
    )
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["context"]["dataset"]["version"] == 2
    assert detail["payment"]["id"] == "pay_maria_3ds_v2"
    assert detail["payment"]["status"] == "requires_action"
    assert detail["status"] == "WAITING_CUSTOMER"
