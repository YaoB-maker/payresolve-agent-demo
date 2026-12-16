from __future__ import annotations

import json
import os
import time
from typing import Any, Callable, Mapping

import httpx

from .mcp_protocol import (
    DEFAULT_LOCAL_TOKEN,
    MCP_PROTOCOL_VERSION,
    McpAuthError as ServerAuthError,
    McpServer,
)
from .observability import AlertService, redact_text
from .store import AgentStore, new_id, utc_now_iso
from .tools import ToolRegistry


class McpClientError(Exception):
    def __init__(self, message: str, *, code: int | None = None, status: int | None = None):
        super().__init__(message)
        self.code = code
        self.status = status


class McpAuthError(McpClientError):
    pass


class McpPermissionError(McpClientError):
    pass


class McpTimeoutError(McpClientError):
    pass


class McpDisconnectedError(McpClientError):
    pass


class McpProtocolError(McpClientError):
    pass


class McpInvalidParamsError(McpClientError):
    pass


class McpToolError(McpClientError):
    pass


TransportCallable = Callable[[str, Mapping[str, str]], tuple[int, str]]


class LocalProtocolTransport:
    """Carries JSON-RPC messages through the same serializer/handler used by HTTP."""

    def __init__(self, server: McpServer, *, client_id: str = "mcp-client"):
        self.server = server
        self.client_id = client_id

    def __call__(self, raw_body: str, headers: Mapping[str, str]) -> tuple[int, str]:
        status, payload = self.server.handle_json(
            raw_body,
            headers=headers,
            transport="local_protocol",
            client_id=self.client_id,
        )
        return status, "" if payload is None else json.dumps(payload, ensure_ascii=False)


class HttpMcpTransport:
    """Synchronous HTTP transport for a real local MCP JSON-RPC endpoint."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 5.0,
        client: httpx.Client | None = None,
    ):
        cleaned = base_url.rstrip("/")
        self.url = cleaned if cleaned.endswith("/mcp") else f"{cleaned}/mcp"
        self.timeout = timeout
        self._owns_client = client is None
        self._client = client or httpx.Client(follow_redirects=False)

    def __call__(self, raw_body: str, headers: Mapping[str, str]) -> tuple[int, str]:
        response = self._client.post(
            self.url,
            content=raw_body.encode("utf-8"),
            headers=dict(headers),
            timeout=self.timeout,
        )
        return response.status_code, response.text

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


class McpClient:
    """MCP JSON-RPC client with initialization, read-only tools and audited degradation."""

    def __init__(
        self,
        *,
        store: AgentStore | None = None,
        base_url: str | None = None,
        server: McpServer | None = None,
        transport: TransportCallable | None = None,
        auth_token: str | None = None,
        role: str = "operator",
        case_id: str | None = None,
        timeout: float = 5.0,
        client_id: str = "payresolve-agent-client",
        trace_id: str | None = None,
        span_id: str | None = None,
    ):
        self.store = store
        self.timeout = float(timeout)
        self.client_id = client_id
        self.trace_id = trace_id
        self.span_id = span_id
        self.auth_token = (
            auth_token
            if auth_token is not None
            else os.getenv("MCP_LOCAL_TOKEN", DEFAULT_LOCAL_TOKEN)
        )
        self.role = role
        self.case_id = case_id
        self._sequence = 0
        self._initialized = False
        self.server_info: dict[str, Any] = {}
        self.protocol_version: str | None = None
        self.transport_name = "custom"

        if transport is not None:
            self._transport = transport
            self.transport_name = "custom"
        elif server is not None:
            self._transport = LocalProtocolTransport(server, client_id=client_id)
            self.transport_name = "local_protocol"
        elif base_url:
            self._transport = HttpMcpTransport(base_url, timeout=self.timeout)
            self.transport_name = "http"
        else:
            raise ValueError("MCP client requires base_url, server, or transport")
        self._http_transport = (
            self._transport if isinstance(self._transport, HttpMcpTransport) else None
        )

    def close(self) -> None:
        if self._http_transport is not None:
            self._http_transport.close()

    def __enter__(self) -> "McpClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {self.auth_token}",
            "X-MCP-Client": self.client_id,
            "X-MCP-Role": self.role,
        }
        if self.case_id:
            headers["X-MCP-Case-Id"] = self.case_id
        return headers

    def _next_id(self) -> int:
        self._sequence += 1
        return self._sequence

    def _trigger_alert(self, **kwargs: Any) -> dict[str, Any] | None:
        if self.store is None:
            return None
        return AlertService(self.store).trigger(
            case_id=self.case_id,
            trace_id=self.trace_id,
            span_id=self.span_id,
            **kwargs,
        )

    def _audit(
        self,
        *,
        method: str,
        status: str,
        duration_ms: float,
        tool: str | None = None,
        error: str | None = None,
        error_code: int | None = None,
        transport: str | None = None,
        http_status: int | None = None,
    ) -> None:
        if self.store is None:
            return
        record = {
            "id": new_id("mcpaud"),
            "direction": "client",
            "method": method,
            "tool": tool,
            "case_id": self.case_id,
            "status": status,
            "error_code": error_code,
            "error": redact_text(error) if error else None,
            "duration_ms": duration_ms,
            "transport": transport or self.transport_name,
            "http_status": http_status,
            "client_id": self.client_id,
            "created_at": utc_now_iso(),
        }
        with self.store.locked() as state:
            audit = state.setdefault("mcp_audit", [])
            audit.append(record)
            if len(audit) > 500:
                del audit[:-500]

    def _send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        notification: bool = False,
        timeout: float | None = None,
    ) -> Any:
        if not self.auth_token:
            self._audit(
                method=method,
                status="denied",
                duration_ms=0,
                error="Missing MCP token",
                error_code=-32001,
            )
            raise McpAuthError("MCP auth token is not configured")
        request_id = None if notification else self._next_id()
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notification:
            payload["id"] = request_id
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        headers = self._headers()
        if method == "initialize":
            headers["MCP-Protocol-Version"] = MCP_PROTOCOL_VERSION
        started = time.perf_counter()
        http_status: int | None = None
        try:
            if timeout is not None and timeout != self.timeout and self._http_transport is not None:
                old_timeout = self._http_transport.timeout
                self._http_transport.timeout = timeout
                try:
                    http_status, raw_response = self._transport(raw, headers)
                finally:
                    self._http_transport.timeout = old_timeout
            else:
                http_status, raw_response = self._transport(raw, headers)
        except httpx.TimeoutException as exc:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            self._audit(
                method=method,
                status="timeout",
                duration_ms=duration_ms,
                error=f"MCP request timed out after {self.timeout}s",
                error_code=-32002,
            )
            if self.store:
                self._trigger_alert(
                    alert_type="mcp_disconnected",
                    severity="high",
                    message=f"MCP {method} timed out after {self.timeout}s",
                    root_cause="tool_failure",
                    detail={"method": method, "kind": "timeout"},
                )
            raise McpTimeoutError(f"MCP request timed out after {self.timeout}s") from exc
        except httpx.RequestError as exc:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            self._audit(
                method=method,
                status="disconnected",
                duration_ms=duration_ms,
                error=f"MCP connection failed: {type(exc).__name__}",
                error_code=-32002,
            )
            if self.store:
                self._trigger_alert(
                    alert_type="mcp_disconnected",
                    severity="high",
                    message=f"MCP {method} disconnected during transport",
                    root_cause="tool_failure",
                    detail={"method": method, "kind": "disconnect"},
                )
            raise McpDisconnectedError("Cannot reach local MCP endpoint") from exc
        except ConnectionError as exc:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            self._audit(
                method=method,
                status="disconnected",
                duration_ms=duration_ms,
                error="MCP transport connection failed",
                error_code=-32002,
            )
            if self.store:
                self._trigger_alert(
                    alert_type="mcp_disconnected",
                    severity="high",
                    message=f"MCP {method} disconnected during transport",
                    root_cause="tool_failure",
                    detail={"method": method, "kind": "disconnect"},
                )
            raise McpDisconnectedError("MCP transport disconnected") from exc

        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        if http_status == 401:
            self._audit(
                method=method,
                status="denied",
                duration_ms=duration_ms,
                error="MCP authentication failed",
                error_code=-32001,
                http_status=http_status,
            )
            if self.store:
                self._trigger_alert(
                    alert_type="mcp_auth_failure",
                    severity="high",
                    message=f"MCP {method} authentication failed",
                    root_cause="tool_failure",
                    detail={"method": method, "http_status": http_status},
                )
            raise McpAuthError("MCP authentication failed", code=-32001, status=401)
        if http_status == 403:
            self._audit(
                method=method,
                status="forbidden",
                duration_ms=duration_ms,
                error="MCP call was forbidden",
                error_code=-32003,
                http_status=http_status,
            )
            raise McpPermissionError("MCP call was forbidden", code=-32003, status=403)
        if http_status is not None and http_status >= 500:
            self._audit(
                method=method,
                status="error",
                duration_ms=duration_ms,
                error=f"MCP server returned HTTP {http_status}",
                error_code=-32603,
                http_status=http_status,
            )
            raise McpProtocolError(
                f"MCP server returned HTTP {http_status}", code=-32603, status=http_status
            )
        if notification:
            if http_status not in {200, 202, 204}:
                self._audit(
                    method=method,
                    status="error",
                    duration_ms=duration_ms,
                    error=f"MCP notification returned HTTP {http_status}",
                    error_code=-32600,
                    http_status=http_status,
                )
                raise McpProtocolError(
                    f"MCP notification returned HTTP {http_status}",
                    code=-32600,
                    status=http_status,
                )
            self._audit(
                method=method,
                status="ok",
                duration_ms=duration_ms,
                http_status=http_status,
            )
            return None

        if not raw_response.strip():
            self._audit(
                method=method,
                status="error",
                duration_ms=duration_ms,
                error="Empty MCP response",
                error_code=-32700,
                http_status=http_status,
            )
            raise McpProtocolError("MCP server returned an empty response", code=-32700)
        try:
            response = json.loads(raw_response)
        except json.JSONDecodeError as exc:
            self._audit(
                method=method,
                status="error",
                duration_ms=duration_ms,
                error="Invalid JSON in MCP response",
                error_code=-32700,
                http_status=http_status,
            )
            raise McpProtocolError("MCP server returned invalid JSON", code=-32700) from exc
        if not isinstance(response, dict) or response.get("jsonrpc") != "2.0":
            self._audit(
                method=method,
                status="error",
                duration_ms=duration_ms,
                error="Malformed JSON-RPC response",
                error_code=-32600,
                http_status=http_status,
            )
            raise McpProtocolError("Malformed JSON-RPC response", code=-32600)
        if response.get("id") != request_id:
            self._audit(
                method=method,
                status="error",
                duration_ms=duration_ms,
                error="JSON-RPC response id mismatch",
                error_code=-32600,
                http_status=http_status,
            )
            raise McpProtocolError("JSON-RPC response id mismatch", code=-32600)
        error = response.get("error")
        if error:
            code = int(error.get("code", -32603))
            message = redact_text(error.get("message", "MCP request failed"))
            self._audit(
                method=method,
                status="error",
                duration_ms=duration_ms,
                error=message,
                error_code=code,
                http_status=http_status,
            )
            if code == -32001:
                raise McpAuthError(message, code=code, status=http_status)
            if code == -32003:
                raise McpPermissionError(message, code=code, status=http_status)
            if code == -32602:
                raise McpInvalidParamsError(message, code=code, status=http_status)
            if code == -32601:
                raise McpProtocolError(message, code=code, status=http_status)
            raise McpProtocolError(message, code=code, status=http_status)
        self._audit(
            method=method,
            status="ok",
            duration_ms=duration_ms,
            http_status=http_status,
        )
        return response.get("result")

    def initialize(self, *, force: bool = False) -> dict[str, Any]:
        if self._initialized and not force:
            return {
                "protocolVersion": self.protocol_version,
                "serverInfo": self.server_info,
                "already_initialized": True,
            }
        result = self._send(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": self.client_id, "version": "1.0.0"},
            },
        )
        if not isinstance(result, dict):
            raise McpProtocolError("Initialize response must be an object")
        self.protocol_version = result.get("protocolVersion")
        self.server_info = dict(result.get("serverInfo") or {})
        self._initialized = True
        try:
            self._send("notifications/initialized", {}, notification=True)
        except Exception:
            # A non-fatal notification failure is audited and the initialized session remains usable.
            pass
        return result

    def list_tools(self) -> list[dict[str, Any]]:
        self.initialize()
        result = self._send("tools/list", {})
        if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            raise McpProtocolError("tools/list response is missing tools")
        return result["tools"]

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        case_context: dict[str, Any] | None = None,
        case_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        self.initialize()
        args = dict(arguments or {})
        if not isinstance(args, dict):
            raise McpInvalidParamsError("MCP tool arguments must be an object", code=-32602)
        if case_context is not None:
            args["case_context"] = case_context
        if case_id is not None:
            args["case_id"] = case_id
        result = self._send(
            "tools/call",
            {"name": name, "arguments": args},
            timeout=timeout,
        )
        if not isinstance(result, dict):
            raise McpProtocolError("tools/call response must be an object")
        if result.get("isError"):
            raise McpToolError("MCP tool reported an error")
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
        content = result.get("content")
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    try:
                        parsed = json.loads(item.get("text", ""))
                    except json.JSONDecodeError:
                        continue
                    if isinstance(parsed, dict):
                        return parsed
        raise McpProtocolError("MCP tool response did not contain an object payload")

    def safe_call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        case_context: dict[str, Any] | None = None,
        case_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        try:
            result = self.call_tool(
                name,
                arguments,
                case_context=case_context,
                case_id=case_id,
                timeout=timeout,
            )
            return {"ok": True, "degraded": False, "tool": name, "result": result}
        except McpClientError as exc:
            error_type = type(exc).__name__
            root_cause = "external_channel" if isinstance(exc, (McpTimeoutError, McpDisconnectedError)) else "tool_failure"
            if self.store:
                self._trigger_alert(
                    alert_type="tool_failure",
                    severity="high",
                    message=f"MCP safe_call_tool degraded for '{name}': {error_type}",
                    root_cause=root_cause,
                    detail={"tool": name, "error_type": error_type, "degraded": True},
                )
            return {
                "ok": False,
                "degraded": True,
                "tool": name,
                "error_type": error_type,
                "error": redact_text(str(exc)),
                "fallback": "local_read_only_snapshot_or_manual_review",
            }


def create_mcp_client(
    store: AgentStore,
    registry: ToolRegistry | None = None,
    *,
    base_url: str | None = None,
    auth_token: str | None = None,
    role: str | None = None,
    case_id: str | None = None,
    timeout: float | None = None,
) -> McpClient:
    configured_url = base_url or os.getenv("MCP_URL") or os.getenv("MCP_SERVER_URL")
    configured_token = auth_token if auth_token is not None else os.getenv("MCP_LOCAL_TOKEN", DEFAULT_LOCAL_TOKEN)
    configured_role = role or os.getenv("MCP_LOCAL_ROLE", "operator")
    configured_cost = case_id or os.getenv("MCP_LOCAL_CASE_ID") or None
    configured_timeout = (
        float(timeout)
        if timeout is not None
        else float(os.getenv("MCP_TIMEOUT_SECONDS", "5"))
    )
    if configured_url:
        return McpClient(
            store=store,
            base_url=configured_url,
            auth_token=configured_token,
            role=configured_role,
            case_id=configured_cost,
            timeout=configured_timeout,
        )
    server = McpServer(store, registry or ToolRegistry(store), token=configured_token)
    return McpClient(
        store=store,
        server=server,
        auth_token=configured_token,
        role=configured_role,
        case_id=configured_cost,
        timeout=configured_timeout,
    )
