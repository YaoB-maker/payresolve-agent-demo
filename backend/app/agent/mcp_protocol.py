from __future__ import annotations

from dataclasses import dataclass
import hmac
import json
import os
import time
from typing import Any, Mapping

from .observability import AlertService, redact_text, summarize_payload
from .store import AgentStore, new_id, utc_now_iso
from .tools import ToolContext, ToolRegistry


MCP_PROTOCOL_VERSION = "2025-06-18"
MCP_SERVER_NAME = "payresolve-local-mcp"
MCP_SERVER_VERSION = "1.0.0"
DEFAULT_LOCAL_TOKEN = "local-mcp-token"


@dataclass(frozen=True)
class McpPrincipal:
    subject: str
    role: str
    case_id: str | None = None


class McpAuthError(Exception):
    pass


def _extract_token(headers: Mapping[str, str] | None) -> str:
    if not headers:
        return ""
    lowered = {str(key).lower(): str(value) for key, value in headers.items()}
    auth = lowered.get("authorization", "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return lowered.get("x-mcp-token", "").strip()


class McpServer:
    """Stateless local MCP JSON-RPC 2.0 endpoint with token authorization and audit."""

    def __init__(
        self,
        store: AgentStore,
        registry: ToolRegistry | None = None,
        *,
        token: str | None = None,
        token_map: dict[str, dict[str, Any]] | None = None,
    ):
        self.store = store
        self.registry = registry or ToolRegistry(store)
        self._default_token = (
            token if token is not None else os.getenv("MCP_LOCAL_TOKEN", DEFAULT_LOCAL_TOKEN)
        )
        self._token_map = token_map or self._load_token_map()

    def _load_token_map(self) -> dict[str, dict[str, Any]]:
        raw = os.getenv("MCP_LOCAL_TOKENS_JSON", "").strip()
        if not raw:
            return {}
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        if not isinstance(loaded, dict):
            return {}
        result: dict[str, dict[str, Any]] = {}
        for access_token, metadata in loaded.items():
            if isinstance(access_token, str) and isinstance(metadata, dict):
                result[access_token] = metadata
        return result

    def authenticate(self, headers: Mapping[str, str] | None) -> McpPrincipal:
        supplied = _extract_token(headers)
        if not supplied:
            raise McpAuthError("Missing MCP bearer token")
        matched: dict[str, Any] | None = None
        matched_token = ""
        for candidate, metadata in self._token_map.items():
            if hmac.compare_digest(supplied, candidate):
                matched = metadata
                matched_token = candidate
                break
        if matched is None and self._default_token and hmac.compare_digest(supplied, self._default_token):
            matched = {
                "subject": "local-operator",
                "role": os.getenv("MCP_LOCAL_ROLE", "operator"),
                "case_id": os.getenv("MCP_LOCAL_CASE_ID") or None,
            }
            matched_token = self._default_token
        if matched is None:
            raise McpAuthError("Invalid MCP bearer token")
        role = str(matched.get("role") or "operator")
        if role not in {"operator", "risk", "finance", "release", "audit", "admin"}:
            raise McpAuthError("MCP token role is not allowed")
        case_id = matched.get("case_id")
        if headers:
            lowered = {str(key).lower(): str(value) for key, value in headers.items()}
            if not case_id and lowered.get("x-mcp-case-id"):
                case_id = lowered["x-mcp-case-id"].strip()
        return McpPrincipal(
            subject=str(matched.get("subject") or f"mcp-{matched_token[:4]}"),
            role=role,
            case_id=str(case_id) if case_id else None,
        )

    @staticmethod
    def _error(request_id: Any, code: int, message: str, data: dict[str, Any] | None = None) -> dict:
        error: dict[str, Any] = {"code": code, "message": redact_text(message)}
        if data:
            error["data"] = data
        return {"jsonrpc": "2.0", "id": request_id, "error": error}

    @staticmethod
    def _result(request_id: Any, result: dict[str, Any]) -> dict:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def handle_json(
        self,
        raw_body: str | bytes,
        *,
        headers: Mapping[str, str] | None = None,
        transport: str = "http",
        client_id: str | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        started = time.perf_counter()
        try:
            text = raw_body.decode("utf-8") if isinstance(raw_body, (bytes, bytearray)) else str(raw_body)
            payload = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._audit(
                method="parse",
                status="error",
                error_code=-32700,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                transport=transport,
                client_id=client_id,
                error=str(exc),
            )
            return 400, self._error(None, -32700, "Parse error: invalid JSON")
        if not isinstance(payload, dict):
            self._audit(
                method="invalid_request",
                status="error",
                error_code=-32600,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                transport=transport,
                client_id=client_id,
                error="Batch or non-object JSON-RPC requests are not supported",
            )
            return 400, self._error(None, -32600, "Invalid Request")
        return self.handle_request(
            payload,
            headers=headers,
            transport=transport,
            client_id=client_id,
            _started=started,
        )

    def handle_request(
        self,
        payload: dict[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
        transport: str = "http",
        client_id: str | None = None,
        _started: float | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        started = _started or time.perf_counter()
        request_id = payload.get("id") if isinstance(payload, dict) else None
        method = payload.get("method") if isinstance(payload, dict) else None
        notification = isinstance(payload, dict) and "id" not in payload
        error_code: int | None = None
        error_message = ""
        tool_name: str | None = None
        case_id: str | None = None
        status = "ok"

        try:
            principal = self.authenticate(headers)
            case_id = principal.case_id
        except McpAuthError as exc:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            self._audit(
                method=str(method or "unknown"),
                tool=tool_name,
                case_id=case_id,
                status="denied",
                error_code=-32001,
                error=str(exc),
                duration_ms=duration_ms,
                transport=transport,
                client_id=client_id,
            )
            AlertService(self.store).trigger(
                alert_type="mcp_auth_failure",
                severity="high",
                message="MCP request rejected due to authentication failure",
                root_cause="tool_failure",
                detail={"transport": transport, "client_id": client_id},
            )
            return 401, self._error(request_id, -32001, "Authentication failed")

        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            error_code, error_message = -32600, "Invalid JSON-RPC 2.0 request"
            return self._finish_error(
                request_id,
                error_code,
                error_message,
                method=str(method or "invalid"),
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=400,
            )
        if not isinstance(method, str) or not method.strip():
            return self._finish_error(
                request_id,
                -32600,
                "Invalid Request: method is required",
                method="invalid",
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=400,
            )
        params = payload.get("params") or {}
        if not isinstance(params, dict):
            return self._finish_error(
                request_id,
                -32602,
                "Invalid params: params must be an object",
                method=method,
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=400,
            )

        if method == "notifications/initialized":
            self._audit(
                method=method,
                case_id=case_id,
                status="ok",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                transport=transport,
                client_id=client_id,
            )
            return 202, None
        if method == "ping":
            response = self._result(request_id, {})
            self._audit(
                method=method,
                case_id=case_id,
                status="ok",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                transport=transport,
                client_id=client_id,
            )
            return 200, None if notification else response
        if method == "initialize":
            requested_version = str(params.get("protocolVersion") or MCP_PROTOCOL_VERSION)
            result = {
                "protocolVersion": requested_version
                if requested_version in {MCP_PROTOCOL_VERSION, "2025-03-26", "2024-11-05"}
                else MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": MCP_SERVER_NAME,
                    "version": MCP_SERVER_VERSION,
                    "toolSchemaVersion": self.registry.version,
                },
                "instructions": (
                    "Read-only payment policy, case snapshot, risk and reconciliation tools. "
                    "MCP cannot execute fund writes or bypass approval."
                ),
            }
            response = self._result(request_id, result)
            self._audit(
                method=method,
                case_id=case_id,
                status="ok",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                transport=transport,
                client_id=client_id,
            )
            return 200, None if notification else response
        if method == "tools/list":
            response = self._result(request_id, {"tools": self.registry.list(mcp=True)})
            self._audit(
                method=method,
                case_id=case_id,
                status="ok",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                transport=transport,
                client_id=client_id,
            )
            return 200, None if notification else response
        if method == "tools/call":
            return self._handle_tool_call(
                request_id,
                params,
                principal=principal,
                started=started,
                transport=transport,
                client_id=client_id,
                notification=notification,
            )

        error_code, error_message = -32601, f"Method not found: {method}"
        response = self._error(request_id, error_code, error_message)
        self._audit(
            method=method,
            case_id=case_id,
            status="error",
            error_code=error_code,
            error=error_message,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            transport=transport,
            client_id=client_id,
        )
        return 200, None if notification else response

    def _handle_tool_call(
        self,
        request_id: Any,
        params: dict[str, Any],
        *,
        principal: McpPrincipal,
        started: float,
        transport: str,
        client_id: str | None,
        notification: bool,
    ) -> tuple[int, dict[str, Any] | None]:
        name = params.get("name")
        arguments = params.get("arguments", {})
        tool_name = name if isinstance(name, str) else None
        case_id = principal.case_id
        if not isinstance(name, str) or not name:
            return self._finish_error(
                request_id,
                -32602,
                "Invalid params: tool name is required",
                method="tools/call",
                tool=tool_name,
                case_id=case_id,
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=200,
            )
        if not isinstance(arguments, dict):
            return self._finish_error(
                request_id,
                -32602,
                "Invalid params: arguments must be an object",
                method="tools/call",
                tool=tool_name,
                case_id=case_id,
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=200,
            )
        try:
            spec = self.registry.get(name)
        except KeyError:
            return self._finish_error(
                request_id,
                -32601,
                f"Tool not found: {name}",
                method="tools/call",
                tool=tool_name,
                case_id=case_id,
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=200,
            )
        if not spec.read_only or not spec.mcp_exposed:
            return self._finish_error(
                request_id,
                -32601,
                f"Tool is not exposed over MCP: {name}",
                method="tools/call",
                tool=tool_name,
                case_id=case_id,
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=200,
            )

        supplied_case_id = arguments.get("case_id")
        if supplied_case_id and not isinstance(supplied_case_id, str):
            return self._finish_error(
                request_id,
                -32602,
                "Invalid params: case_id must be a string",
                method="tools/call",
                tool=tool_name,
                case_id=case_id,
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=200,
            )
        if supplied_case_id and principal.case_id and supplied_case_id != principal.case_id:
            return self._finish_error(
                request_id,
                -32003,
                "Forbidden: case scope mismatch",
                method="tools/call",
                tool=tool_name,
                case_id=case_id,
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=403,
            )
        case_id = principal.case_id or supplied_case_id
        case_context = arguments.pop("case_context", None)
        if case_context is not None and not isinstance(case_context, dict):
            return self._finish_error(
                request_id,
                -32602,
                "Invalid params: case_context must be an object",
                method="tools/call",
                tool=tool_name,
                case_id=case_id,
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=200,
            )
        if isinstance(case_context, dict):
            context_case = case_context.get("case_id")
            if case_id and context_case and str(context_case) != str(case_id):
                return self._finish_error(
                    request_id,
                    -32003,
                    "Forbidden: case_context is outside the bound case scope",
                    method="tools/call",
                    tool=tool_name,
                    case_id=case_id,
                    started=started,
                    transport=transport,
                    client_id=client_id,
                    status_code=403,
                )
            case_id = case_id or (str(context_case) if context_case else None)
        context = ToolContext(
            case_id=str(case_id or ""),
            allowed_case_id=str(principal.case_id) if principal.case_id else None,
            customer_id=str((case_context or {}).get("customer_id") or ""),
            role=principal.role,
            caller_agent="mcp_client",
            case_context=case_context or {},
        )
        try:
            result = self.registry.invoke(name, arguments, context)
        except KeyError as exc:
            return self._finish_error(
                request_id,
                -32601,
                str(exc),
                method="tools/call",
                tool=tool_name,
                case_id=case_id,
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=200,
            )
        except ValueError as exc:
            return self._finish_error(
                request_id,
                -32602,
                f"Invalid params: {exc}",
                method="tools/call",
                tool=tool_name,
                case_id=case_id,
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=200,
            )
        except PermissionError as exc:
            return self._finish_error(
                request_id,
                -32003,
                f"Forbidden: {exc}",
                method="tools/call",
                tool=tool_name,
                case_id=case_id,
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=403,
            )
        except Exception as exc:
            return self._finish_error(
                request_id,
                -32603,
                f"Internal tool error: {type(exc).__name__}",
                method="tools/call",
                tool=tool_name,
                case_id=case_id,
                started=started,
                transport=transport,
                client_id=client_id,
                status_code=200,
            )

        response = self._result(
            request_id,
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(result, ensure_ascii=False, sort_keys=True),
                    }
                ],
                "structuredContent": result,
                "isError": False,
            },
        )
        self._audit(
            method="tools/call",
            tool=name,
            case_id=case_id,
            status="ok",
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            transport=transport,
            client_id=client_id,
        )
        return 200, None if notification else response

    def _finish_error(
        self,
        request_id: Any,
        code: int,
        message: str,
        *,
        method: str,
        tool: str | None = None,
        case_id: str | None = None,
        started: float,
        transport: str,
        client_id: str | None,
        status_code: int,
    ) -> tuple[int, dict[str, Any]]:
        self._audit(
            method=method,
            tool=tool,
            case_id=case_id,
            status="error",
            error_code=code,
            error=message,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            transport=transport,
            client_id=client_id,
        )
        return status_code, self._error(request_id, code, message)

    def _audit(
        self,
        *,
        method: str,
        status: str,
        duration_ms: float,
        transport: str,
        client_id: str | None,
        tool: str | None = None,
        case_id: str | None = None,
        error_code: int | None = None,
        error: str | None = None,
    ) -> None:
        record = {
            "id": new_id("mcpaud"),
            "direction": "server",
            "method": method,
            "tool": tool,
            "case_id": case_id,
            "status": status,
            "error_code": error_code,
            "error": redact_text(error) if error else None,
            "duration_ms": duration_ms,
            "transport": transport,
            "client_id": client_id,
            "created_at": utc_now_iso(),
        }
        with self.store.locked() as state:
            audit = state.setdefault("mcp_audit", [])
            audit.append(record)
            if len(audit) > 500:
                del audit[:-500]
            self.store.append_audit(
                state,
                action="mcp.request",
                actor=client_id or "mcp_client",
                detail={
                    "method": method,
                    "tool": tool,
                    "status": status,
                    "error_code": error_code,
                },
            )
