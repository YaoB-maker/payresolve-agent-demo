from __future__ import annotations

import argparse
import json
import sys
import time

import httpx


DEMO_PASSWORD = "demo123"
ACCOUNTS = {
    "operator": "operator@payresolve.local",
    "risk": "risk@payresolve.local",
    "release": "release@payresolve.local",
    "audit": "audit@payresolve.local",
}


def require(response: httpx.Response, expected: int = 200) -> dict:
    if response.status_code != expected:
        raise RuntimeError(
            f"{response.request.method} {response.request.url.path} returned "
            f"{response.status_code}: {response.text[:500]}"
        )
    payload = response.json()
    if not isinstance(payload, dict):
        raise RuntimeError(
            f"{response.request.method} {response.request.url.path} did not return an object"
        )
    return payload


def login(client: httpx.Client, role: str) -> httpx.Client:
    role_client = httpx.Client(
        base_url=str(client.base_url),
        timeout=client.timeout,
        follow_redirects=True,
    )
    require(
        role_client.post(
            "/api/auth/login",
            json={"email": ACCOUNTS[role], "password": DEMO_PASSWORD},
        )
    )
    return role_client


def wait_for_health(base_url: str, timeout_seconds: float) -> dict:
    deadline = time.time() + timeout_seconds
    last_error = ""
    while time.time() < deadline:
        try:
            response = httpx.get(f"{base_url.rstrip('/')}/health", timeout=5)
            if response.status_code == 200:
                payload = response.json()
                if payload.get("ok"):
                    return payload
            last_error = f"HTTP {response.status_code}: {response.text[:200]}"
        except Exception as exc:
            last_error = str(exc)
        time.sleep(2)
    raise RuntimeError(f"Service did not become healthy in {timeout_seconds}s: {last_error}")


def run_smoke(base_url: str, *, reset_scenario: bool = False) -> dict:
    base_url = base_url.rstrip("/")
    health = wait_for_health(base_url, 90)
    external_payment_verified = health.get("external_payment_verified")
    cloud_deployment = health.get("cloud_deployment")
    if external_payment_verified is not False or cloud_deployment != "not_verified":
        raise RuntimeError(
            "Health report does not match the local-only demo boundary: "
            f"external_payment_verified={external_payment_verified}, "
            f"cloud_deployment={cloud_deployment}"
        )
    clients: dict[str, httpx.Client] = {}
    anonymous = httpx.Client(base_url=base_url)
    try:
        clients = {role: login(httpx.Client(base_url=base_url), role) for role in ACCOUNTS}
        require(anonymous.get("/api/cases"), expected=401)

        operator = clients["operator"]
        risk = clients["risk"]
        audit = clients["audit"]
        release = clients["release"]
        require(
            audit.post("/api/scenarios/saas_duplicate_charge/start", json={}),
            expected=403,
        )
        scenarios = require(operator.get("/api/scenarios"))
        if len(scenarios.get("scenarios") or scenarios.get("items") or []) < 5:
            raise RuntimeError("Expected at least five runnable scenarios")

        case = require(
            operator.post(
                "/api/scenarios/saas_duplicate_charge/start",
                json={"reset": reset_scenario},
            )
        )
        case_id = case["id"]
        if case.get("status") != "WAITING_APPROVAL":
            raise RuntimeError(f"Unexpected initial case state: {case.get('status')}")

        require(
            release.post(
                f"/api/cases/{case_id}/approve",
                json={"reason": "smoke: release role must be denied"},
            ),
            expected=403,
        )
        require(
            risk.post(
                f"/api/cases/{case_id}/approve",
                json={"reason": "smoke: independent approval"},
            )
        )
        before = require(operator.get("/api/ledger"))
        executed = require(operator.post(f"/api/cases/{case_id}/execute"))
        if executed.get("status") != "RESOLVED":
            raise RuntimeError(f"Case execution did not resolve: {executed.get('status')}")

        repeated = require(operator.post(f"/api/cases/{case_id}/execute"))
        if repeated.get("status") != "RESOLVED":
            raise RuntimeError("Repeated execution was not idempotent")
        refunds = repeated.get("refunds") or []
        if len(refunds) != 1 or int(refunds[0].get("amount_minor", 0)) != 12000:
            raise RuntimeError(f"Unexpected refund result: {refunds}")

        ledger = require(operator.get("/api/ledger"))
        if ledger.get("balanced") is not True:
            raise RuntimeError("Ledger is not balanced after refund")
        if int(ledger.get("voucher_count", 0)) <= int(before.get("voucher_count", 0)):
            raise RuntimeError("Expected a new balanced refund voucher")

        denied_events = require(audit.get("/api/audit?action=rbac.denied"))
        if int(denied_events.get("count", 0)) < 2:
            raise RuntimeError("RBAC denials were not recorded in audit")
        forbidden_policy = operator.post(
            "/api/releases/rollback",
            json={"release_id": "unused", "reason": "smoke"},
        )
        if forbidden_policy.status_code not in {403, 404, 405}:
            raise RuntimeError("Unexpected response for operator release rollback")

        return {
            "ok": True,
            "base_url": base_url,
            "health": health.get("status"),
            "case_id": case_id,
            "refund_amount_minor": refunds[0]["amount_minor"],
            "refund_currency": refunds[0].get("currency"),
            "ledger_balanced": ledger.get("balanced"),
            "voucher_count": ledger.get("voucher_count"),
            "rbac_denials_audited": denied_events.get("count"),
            "external_payment_verified": external_payment_verified,
            "cloud_deployment": cloud_deployment,
        }
    finally:
        anonymous.close()
        for client in clients.values():
            client.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run PayResolve API smoke checks.")
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="API base URL (default: http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--reset-scenario",
        action="store_true",
        help="Reset the synthetic main scenario before running the smoke flow.",
    )
    args = parser.parse_args()
    try:
        result = run_smoke(args.base_url, reset_scenario=args.reset_scenario)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
