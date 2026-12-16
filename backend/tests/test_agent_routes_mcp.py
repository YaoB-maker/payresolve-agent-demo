from __future__ import annotations

import json

import pytest

from app.agent.mcp_client import McpClient
from app.agent.mcp_protocol import McpServer
from app.agent.store import AgentStore


def _mcp_post(client, payload, token: str | None = "local-mcp-token"):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/mcp", content=json.dumps(payload), headers=headers)


def test_policy_prompt_and_evaluation_routes(client, auth_headers) -> None:
    audit_headers = auth_headers("audit")
    operator_headers = auth_headers("operator")

    policies = client.get("/api/policies", headers=operator_headers)
    assert policies.status_code == 200
    policy_payload = policies.json()
    assert policy_payload["total"] == 9
    assert policy_payload["published_count"] == 8
    assert policy_payload["archived_count"] == 1
    assert policy_payload["category_count"] == 8

    search = client.get(
        "/api/policies/search",
        params={
            "q": "3DS SCA renewals",
            "as_of": "2026-12-14",
            "region": "EU",
            "currency": "EUR",
            "channel": "stripe",
        },
        headers=operator_headers,
    )
    assert search.status_code == 200
    assert search.json()["items"][0]["doc_id"] == "POL-EU-004"

    versions = client.get(
        "/api/policies/POL-REF-001/versions",
        headers=operator_headers,
    )
    assert versions.status_code == 200
    assert set(versions.json()["versions"]) == {"v2", "v3"}

    prompts = client.get("/api/prompts", headers=audit_headers)
    assert prompts.status_code == 200
    prompt_items = prompts.json()["items"]
    planner_active = next(item for item in prompt_items if item["id"] == "planner-v1")
    assert planner_active["is_active"] is True
    assert planner_active["status"] == "active"

    diff = client.post(
        "/api/prompts/compare",
        json={"prompt_a": "planner-v1", "prompt_b": "planner-v2", "run": False},
        headers=operator_headers,
    )
    assert diff.status_code == 200
    assert diff.json()["changed_lines"] > 0

    blocked_activate = client.post(
        "/api/prompts/planner-v2/activate",
        json={},
        headers=operator_headers,
    )
    assert blocked_activate.status_code == 403

    audit_run = client.post(
        "/api/evaluations/run",
        json={"mode": "script", "case_ids": ["REF-003"]},
        headers=audit_headers,
    )
    assert audit_run.status_code == 403

    latest_empty = client.get("/api/evaluations/latest", headers=audit_headers)
    assert latest_empty.status_code == 200
    assert latest_empty.json() is None
    assert latest_empty.headers["x-evaluation-status"] == "not_run"

    run = client.post(
        "/api/evaluations/run",
        json={"mode": "script", "case_ids": ["REF-003"]},
        headers=operator_headers,
    )
    assert run.status_code == 200, run.text
    report = run.json()
    assert report["mode"] == "script"
    assert report["status"] == "completed"
    assert report["dataset_size"] == 1
    assert report["results"][0]["id"] == "REF-003"

    latest = client.get("/api/evaluations/latest", headers=audit_headers)
    assert latest.status_code == 200
    assert latest.json()["id"] == report["id"]
    assert latest.headers["x-evaluation-status"] == "completed"

    latest_small = client.get(
        "/api/evaluations/latest?dataset_size=1",
        headers=audit_headers,
    )
    assert latest_small.status_code == 200
    assert latest_small.json()["id"] == report["id"]

    latest_full = client.get(
        "/api/evaluations/latest?dataset_size=100",
        headers=audit_headers,
    )
    assert latest_full.status_code == 200
    assert latest_full.json() is None
    assert latest_full.headers["x-evaluation-status"] == "not_run"

    invalid_size = client.get(
        "/api/evaluations/latest?dataset_size=0",
        headers=audit_headers,
    )
    assert invalid_size.status_code == 422

    no_key = client.post(
        "/api/evaluations/run",
        json={"mode": "agnes", "case_ids": ["REF-003"]},
        headers=operator_headers,
    )
    assert no_key.status_code == 503
    assert "API key" in no_key.json()["detail"]


def test_memory_and_mcp_metadata_routes(client, auth_headers) -> None:
    operator_headers = auth_headers("operator")
    audit_headers = auth_headers("audit")

    upsert = client.post(
        "/api/memories/cust_route",
        json={"key": "language", "value": "en", "confirmed": True},
        headers=operator_headers,
    )
    assert upsert.status_code == 200
    denied = client.post(
        "/api/memories/cust_route",
        json={"key": "language", "value": "fr", "confirmed": True},
        headers=audit_headers,
    )
    assert denied.status_code == 403
    listed = client.get("/api/memories/cust_route", headers=audit_headers)
    assert listed.status_code == 200
    assert listed.json()["items"][0]["value"] == "en"
    deleted = client.delete(
        "/api/memories/cust_route/language",
        headers=operator_headers,
    )
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True

    tools = client.get("/api/mcp/tools", headers=audit_headers)
    assert tools.status_code == 200
    payload = tools.json()
    assert payload["total"] == 17
    assert payload["mcp_count"] == 8
    assert all(item["read_only"] is True for item in payload["mcp_tools"])


def test_mcp_http_jsonrpc_auth_tools_and_audit(client, auth_headers) -> None:
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}},
    }
    missing_auth = _mcp_post(client, initialize, token=None)
    assert missing_auth.status_code == 401
    assert missing_auth.json()["error"]["code"] == -32001

    ok_init = _mcp_post(client, initialize)
    assert ok_init.status_code == 200
    assert ok_init.json()["result"]["serverInfo"]["name"] == "payresolve-local-mcp"

    listed = _mcp_post(client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert listed.status_code == 200
    tools = listed.json()["result"]["tools"]
    assert len(tools) == 8
    assert all(item["annotations"]["readOnlyHint"] is True for item in tools)

    denied_write = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "execute_refund", "arguments": {}},
        },
    )
    assert denied_write.status_code == 200
    assert denied_write.json()["error"]["code"] == -32601

    searched = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "search_policy",
                "arguments": {
                    "query": "duplicate capture refund",
                    "region": "US",
                    "currency": "USD",
                    "as_of": "2026-12-14",
                },
            },
        },
    )
    assert searched.status_code == 200
    result = searched.json()["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["items"]

    audit = client.get("/api/mcp/audit", headers=auth_headers("audit"))
    assert audit.status_code == 200
    assert audit.json()["total"] >= 4
    assert any(item["status"] == "denied" for item in audit.json()["items"])

    invalid_json = client.post(
        "/mcp",
        content="{bad-json",
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer local-mcp-token",
        },
    )
    assert invalid_json.status_code == 400
    assert invalid_json.json()["error"]["code"] == -32700


def test_mcp_client_disconnect_degrades_and_alerts(tmp_path) -> None:
    store = AgentStore(tmp_path / "state.json")

    def disconnected(_raw_body: str, _headers) -> tuple[int, str]:
        raise ConnectionError("socket closed")

    with McpClient(
        store=store,
        transport=disconnected,
        auth_token="local-mcp-token",
        case_id="CASE-DISONNECT",
    ) as client:
        degraded = client.safe_call_tool("search_policy", {"query": "refund"})
        assert degraded["ok"] is False
        assert degraded["degraded"] is True
        assert degraded["error_type"] == "McpDisconnectedError"
    alerts = store.read()["alerts"]
    assert any(item["type"] == "mcp_disconnected" for item in alerts)
    audit = store.read()["mcp_audit"]
    assert any(item["status"] == "disconnected" for item in audit)


def test_mcp_local_protocol_round_trip(tmp_path) -> None:
    store = AgentStore(tmp_path / "state.json")
    server = McpServer(store, token="test-token")
    with McpClient(store=store, server=server, auth_token="test-token") as client:
        initialized = client.initialize()
        assert initialized["protocolVersion"] == "2025-06-18"
        tools = client.list_tools()
        assert len(tools) == 8
        result = client.call_tool(
            "get_case_snapshot",
            case_id="CASE-MCP",
            case_context={
                "case_id": "CASE-MCP",
                "customer_id": "cust_mcp",
                "payment_id": "pay_mcp",
                "currency": "USD",
            },
        )
        assert result["case_id"] == "CASE-MCP"
        assert result["data"]["payment_id"] == "pay_mcp"

