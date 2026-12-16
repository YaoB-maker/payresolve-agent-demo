from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable

from .observability import AlertService, TraceBuilder, redact_text, summarize_payload
from .store import AgentStore
from .tools import canonical_hash


DEFAULT_AGNES_BASE_URL = "https://api.agnes-ai.cn/v1"
DEFAULT_AGNES_MODEL = "agnes-3.0-flash"
_TOKEN_PATTERN = re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{12,}")
_PROVIDER_HEADINGS = {
    "deepseek",
    "github",
    "github-token",
    "openai",
    "anthropic",
    "gemini",
    "qwen",
    "dashscope",
}


class ModelGatewayError(Exception):
    def __init__(self, message: str, *, root_cause: str = "tool_failure", retryable: bool = False):
        super().__init__(message)
        self.root_cause = root_cause
        self.retryable = retryable


class ModelConfigurationError(ModelGatewayError):
    def __init__(self, message: str):
        super().__init__(message, root_cause="tool_failure", retryable=False)


class ModelUnavailableError(ModelGatewayError):
    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message, root_cause="tool_failure", retryable=retryable)


class ModelOutputError(ModelGatewayError):
    def __init__(self, message: str):
        super().__init__(message, root_cause="model_hallucination", retryable=False)


class SecretValue:
    __slots__ = ("_secret",)

    def __init__(self, secret: str):
        self._secret = secret

    def reveal(self) -> str:
        return self._secret

    def __bool__(self) -> bool:
        return bool(self._secret)

    def __repr__(self) -> str:
        return "SecretValue([REDACTED])"

    def __str__(self) -> str:
        return "[REDACTED]"


@dataclass(frozen=True)
class ResolvedKey:
    value: SecretValue | None
    source: str


def _normalize_provider_heading(line: str) -> str:
    cleaned = line.strip().lower().strip("#*>-: ")
    cleaned = re.sub(r"[：:].*$", "", cleaned)
    return cleaned.strip()


def extract_key_from_markdown(text: str) -> str | None:
    """Extract the Agnes token from a local key file without exposing other provider tokens."""
    lines = text.splitlines()
    agnes_lines = [index for index, line in enumerate(lines) if "agnes" in line.lower()]
    for start in agnes_lines:
        window: list[str] = []
        for index in range(start, min(len(lines), start + 12)):
            line = lines[index]
            if index > start:
                heading = _normalize_provider_heading(line)
                if heading in _PROVIDER_HEADINGS:
                    break
            window.append(line)
        for line in window:
            match = _TOKEN_PATTERN.search(line)
            if match:
                return match.group(0)
        for line in window:
            if re.search(r"(?i)(?:api[_ -]?key|key|密钥)\s*[:：=]\s*(.+)", line):
                candidate = line.split(":", 1)[-1] if ":" in line else line.split("：", 1)[-1]
                candidate = candidate.strip().strip("`\"' ")
                if len(candidate) >= 12 and " " not in candidate:
                    return candidate
    all_tokens = _TOKEN_PATTERN.findall(text)
    if len(all_tokens) == 1:
        return all_tokens[0]
    return None


def resolve_agnes_key(
    *,
    api_key: str | None = None,
    key_file: str | None = None,
) -> ResolvedKey:
    explicit_api_key = (api_key or "").strip()
    if explicit_api_key:
        return ResolvedKey(value=SecretValue(explicit_api_key), source="argument")
    env_key = os.getenv("AGNES_API_KEY", "").strip()
    if env_key:
        return ResolvedKey(value=SecretValue(env_key), source="env")
    configured_file = (key_file or os.getenv("AGNES_KEY_FILE") or "").strip()
    if not configured_file:
        return ResolvedKey(value=None, source="missing")
    path = Path(configured_file).expanduser()
    if not path.is_file():
        return ResolvedKey(value=None, source="file_not_found")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ResolvedKey(value=None, source="file_unreadable")
    extracted = extract_key_from_markdown(text)
    if not extracted:
        return ResolvedKey(value=None, source="file_token_not_found")
    return ResolvedKey(value=SecretValue(extracted), source="file")


@dataclass
class ModelResponse:
    content: str
    tool_calls: list[dict[str, Any]]
    model: str
    mode: str
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    estimated_cost_usd: float
    cost_basis: str
    finish_reason: str | None = None
    function_calling_supported: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "tool_calls": self.tool_calls,
            "model": self.model,
            "mode": self.mode,
            "latency_ms": self.latency_ms,
            "usage": {
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "total_tokens": self.total_tokens,
            },
            "estimated_cost_usd": self.estimated_cost_usd,
            "cost_basis": self.cost_basis,
            "finish_reason": self.finish_reason,
            "function_calling_supported": self.function_calling_supported,
        }


@dataclass
class ToolLoopResult:
    output: dict[str, Any] | None
    output_format: str
    responses: list[ModelResponse] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    rounds: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    stop_reason: str = "completed"
    errors: list[str] = field(default_factory=list)
    raw_text: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "output": self.output,
            "output_format": self.output_format,
            "tool_calls": self.tool_calls,
            "rounds": self.rounds,
            "total_tokens": self.total_tokens,
            "cost_usd": round(self.cost_usd, 8),
            "latency_ms": round(self.latency_ms, 2),
            "stop_reason": self.stop_reason,
            "errors": self.errors,
            "responses": [item.as_dict() for item in self.responses],
        }


def estimate_tokens(text: str) -> int:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin = len(text) - cjk
    return max(1, cjk // 2 + latin // 4)


def _parse_json_object(content: str) -> dict[str, Any] | None:
    cleaned = (content or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            parsed = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError:
            return None
    return parsed if isinstance(parsed, dict) else None


def inline_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Inlines Pydantic $defs for providers that expect flat tool schemas."""
    root = json.loads(json.dumps(schema))
    defs = root.pop("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                ref = node["$ref"]
                target = defs.get(ref.rsplit("/", 1)[-1], {})
                merged = dict(target)
                merged.update({key: value for key, value in node.items() if key != "$ref"})
                return resolve(merged)
            return {key: resolve(value) for key, value in node.items() if key not in {"$defs", "title"}}
        if isinstance(node, list):
            return [resolve(item) for item in node]
        return node

    return resolve(root)


class AgnesOpenAIClient:
    """OpenAI-compatible transport for Agnes chat completions with native tools."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        timeout: float = 45.0,
        sdk_client: Any = None,
    ):
        self._api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        self._client = sdk_client
        if self._client is None:
            try:
                from openai import OpenAI
            except ImportError as exc:
                raise ModelConfigurationError("The openai package is required for Agnes mode") from exc
            self._client = OpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=timeout,
                max_retries=0,
            )

    def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        response_format: dict[str, Any] | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice if tool_choice is not None else "auto"
        if response_format:
            kwargs["response_format"] = response_format
        response = self._client.chat.completions.create(**kwargs)
        choice = response.choices[0]
        message = choice.message
        content = getattr(message, "content", None)
        if isinstance(content, list):
            content = "".join(
                str(item.get("text", ""))
                if isinstance(item, dict)
                else str(getattr(item, "text", ""))
                for item in content
            )
        tool_calls = []
        for call in getattr(message, "tool_calls", None) or []:
            function = getattr(call, "function", None)
            if function is None and isinstance(call, dict):
                function = call.get("function", {})
            name = getattr(function, "name", None)
            raw_arguments = getattr(function, "arguments", None)
            if isinstance(function, dict):
                name = function.get("name")
                raw_arguments = function.get("arguments")
            call_id = getattr(call, "id", None)
            if isinstance(call, dict):
                call_id = call.get("id")
            try:
                arguments = json.loads(raw_arguments or "{}")
                argument_error = None
            except (json.JSONDecodeError, TypeError):
                arguments = {}
                argument_error = "Tool arguments were not valid JSON"
            tool_calls.append(
                {
                    "id": str(call_id or f"call_{len(tool_calls) + 1}"),
                    "name": str(name or ""),
                    "arguments": arguments if isinstance(arguments, dict) else {},
                    "argument_error": argument_error,
                }
            )
        usage = getattr(response, "usage", None)
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0
        total_tokens = int(getattr(usage, "total_tokens", 0) or 0) if usage else 0
        if total_tokens <= 0:
            total_tokens = prompt_tokens + completion_tokens
        return {
            "content": content or "",
            "tool_calls": tool_calls,
            "finish_reason": getattr(choice, "finish_reason", None),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
        }


class DemoScriptModel:
    """Deterministic offline response adapter. It never claims to be a real LLM."""

    model_name = "Demo Script"

    def complete(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        script_output: dict[str, Any] | None = None,
        script_tool_calls: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        if script_output is not None:
            content = json.dumps(script_output, ensure_ascii=False, sort_keys=True)
        else:
            last_user = next(
                (
                    str(item.get("content", ""))
                    for item in reversed(messages)
                    if item.get("role") == "user"
                ),
                "",
            )
            content = json.dumps(
                {
                    "mode": "Demo Script",
                    "decision": "manual_review",
                    "action": "manual_review",
                    "reason": "Deterministic offline response; execute case rules through the script workflow.",
                    "user_message_summary": redact_text(last_user, limit=120),
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        tool_calls = []
        for index, item in enumerate(script_tool_calls or []):
            tool_calls.append(
                {
                    "id": str(item.get("id") or f"demo_call_{index + 1}"),
                    "name": str(item.get("name") or ""),
                    "arguments": dict(item.get("arguments") or {}),
                    "argument_error": None,
                }
            )
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        prompt_tokens = estimate_tokens(json.dumps(messages, ensure_ascii=False))
        completion_tokens = estimate_tokens(content)
        return {
            "content": content,
            "tool_calls": tool_calls,
            "finish_reason": "stop" if not tool_calls else "tool_calls",
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "latency_ms": elapsed,
        }


class ModelGateway:
    """Unified Demo Script / Agnes model gateway with usage, latency and cost accounting."""

    def __init__(
        self,
        *,
        mode: str | None = None,
        store: AgentStore | None = None,
        api_key: SecretValue | None = None,
        key_file: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        agnes_client: Any = None,
        cost_rates: tuple[float, float, str] | None = None,
    ):
        requested = (mode or os.getenv("DEMO_MODEL") or "script").strip().lower()
        aliases = {"demo": "script", "offline": "script", "real": "agnes", "live": "agnes"}
        requested = aliases.get(requested, requested)
        if requested not in {"script", "agnes"}:
            raise ValueError("Model mode must be 'script' or 'agnes'")
        self.mode = requested
        self.store = store
        self.base_url = (base_url or os.getenv("AGNES_BASE_URL") or DEFAULT_AGNES_BASE_URL).rstrip("/")
        self.model_name = (
            model_name
            or os.getenv("AGNES_MODEL")
            or (DEFAULT_AGNES_MODEL if requested == "agnes" else "Demo Script")
        )
        self.timeout = float(timeout if timeout is not None else os.getenv("AGNES_TIMEOUT_SECONDS", "45"))
        self.max_retries = int(max_retries if max_retries is not None else os.getenv("AGNES_MAX_RETRIES", "1"))
        try:
            self.temperature = float(
                temperature
                if temperature is not None
                else os.getenv("AGNES_TEMPERATURE", "0")
            )
        except ValueError:
            self.temperature = 0.0
        raw_max_tokens = (
            max_tokens
            if max_tokens is not None
            else os.getenv("AGNES_MAX_TOKENS")
        )
        try:
            self.max_tokens = int(raw_max_tokens) if raw_max_tokens not in {None, ""} else None
        except (TypeError, ValueError):
            self.max_tokens = None
        self._key: ResolvedKey
        if requested == "agnes":
            if api_key is not None:
                self._key = ResolvedKey(api_key, "argument")
            else:
                self._key = resolve_agnes_key(key_file=key_file)
            if not self._key.value:
                raise ModelConfigurationError(
                    "Agnes API key is not configured. Set AGNES_API_KEY or AGNES_KEY_FILE."
                )
        else:
            self._key = resolve_agnes_key(key_file=key_file) if (api_key or key_file or os.getenv("AGNES_KEY_FILE")) else ResolvedKey(None, "not_required")

        if cost_rates is not None:
            self.input_cost_per_million, self.output_cost_per_million, self.cost_basis = cost_rates
        else:
            raw_input = os.getenv("AGNES_INPUT_USD_PER_MTOK")
            raw_output = os.getenv("AGNES_OUTPUT_USD_PER_MTOK")
            try:
                self.input_cost_per_million = float(raw_input) if raw_input is not None else 0.0
                self.output_cost_per_million = float(raw_output) if raw_output is not None else 0.0
                self.cost_basis = (
                    "configured_per_million_tokens"
                    if raw_input is not None and raw_output is not None
                    else "not_configured_zero"
                )
            except ValueError:
                self.input_cost_per_million = 0.0
                self.output_cost_per_million = 0.0
                self.cost_basis = "invalid_rate_env_zero"

        self._script_model = DemoScriptModel()
        self._agnes_client = agnes_client
        if requested == "agnes" and self._agnes_client is None:
            self._agnes_client = AgnesOpenAIClient(
                api_key=self._key.value.reveal() if self._key.value else "",
                base_url=self.base_url,
                timeout=self.timeout,
            )

    @property
    def model(self) -> str:
        return self._script_model.model_name if self.mode == "script" else self.model_name

    def availability(self) -> dict[str, Any]:
        return {
            "requested_mode": self.mode,
            "ready": self.mode == "script" or bool(self._key.value),
            "model": self.model,
            "base_url": self.base_url if self.mode == "agnes" else None,
            "key_source": self._key.source,
            "key_configured": bool(self._key.value),
            "cost_basis": self.cost_basis,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "function_calling": "native_tools" if self.mode == "agnes" else "deterministic_script",
            "real_model_enabled": (os.getenv("ENABLE_REAL_MODEL", "").strip().lower() in {"1", "true", "yes", "on"}),
        }

    @staticmethod
    def _accepts_parameter(callable_obj: Any, name: str) -> bool:
        try:
            signature = inspect.signature(callable_obj)
        except (TypeError, ValueError):
            return True
        return name in signature.parameters or any(
            parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in signature.parameters.values()
        )

    def estimate_cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        value = (
            prompt_tokens * self.input_cost_per_million
            + completion_tokens * self.output_cost_per_million
        ) / 1_000_000
        return round(value, 8)

    @staticmethod
    def _is_retryable(exc: Exception) -> bool:
        status = getattr(exc, "status_code", None)
        if status in {408, 409, 429} or (isinstance(status, int) and status >= 500):
            return True
        name = type(exc).__name__.lower()
        return any(word in name for word in ("timeout", "connection", "ratelimit", "internalserver"))

    def _safe_error(self, exc: Exception) -> str:
        secret = self._key.value.reveal() if self._key.value else ""
        message = f"{type(exc).__name__}: {exc}"
        if secret:
            message = message.replace(secret, "[REDACTED_SECRET]")
        return redact_text(message, limit=400)

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        response_format: dict[str, Any] | None = None,
        script_output: dict[str, Any] | None = None,
        script_tool_calls: list[dict[str, Any]] | None = None,
        trace: TraceBuilder | None = None,
        parent_span_id: str | None = None,
        agent: str = "coordinator",
        case_id: str | None = None,
    ) -> ModelResponse:
        span_id = None
        if trace is not None:
            span_id = trace.start_span(
                agent=agent,
                kind="model",
                parent_id=parent_span_id,
                input_summary={
                    "model": self.model,
                    "mode": self.mode,
                    "message_count": len(messages),
                    "tool_names": [
                        ((item.get("function") or {}).get("name") if isinstance(item, dict) else None)
                        for item in (tools or [])
                    ],
                },
            )
        started = time.perf_counter()
        raw: dict[str, Any] | None = None
        try:
            if self.mode == "script":
                raw = self._script_model.complete(
                    messages=messages,
                    tools=tools,
                    script_output=script_output,
                    script_tool_calls=script_tool_calls,
                )
                latency_ms = float(raw.get("latency_ms", 0.0))
                prompt_tokens = int(raw.get("prompt_tokens", 0))
                completion_tokens = int(raw.get("completion_tokens", 0))
                total_tokens = int(raw.get("total_tokens", prompt_tokens + completion_tokens))
                cost = 0.0
            else:
                attempts = max(0, self.max_retries) + 1
                last_error: Exception | None = None
                for attempt in range(attempts):
                    try:
                        request_kwargs: dict[str, Any] = {
                            "model": self.model_name,
                            "messages": messages,
                            "tools": tools,
                            "tool_choice": tool_choice,
                            "response_format": response_format,
                        }
                        if self._accepts_parameter(
                            self._agnes_client.complete, "temperature"
                        ):
                            request_kwargs["temperature"] = self.temperature
                        if self.max_tokens is not None and self._accepts_parameter(
                            self._agnes_client.complete, "max_tokens"
                        ):
                            request_kwargs["max_tokens"] = self.max_tokens
                        raw = self._agnes_client.complete(
                            **request_kwargs,
                        )
                        break
                    except Exception as exc:
                        last_error = exc
                        if attempt + 1 >= attempts or not self._is_retryable(exc):
                            break
                        time.sleep(min(2.0, 0.35 * (2**attempt)))
                if raw is None:
                    assert last_error is not None
                    safe = self._safe_error(last_error)
                    status = getattr(last_error, "status_code", None)
                    retryable = self._is_retryable(last_error)
                    raise ModelUnavailableError(
                        f"Agnes request failed (status={status}): {safe}",
                        retryable=retryable,
                    )
                latency_ms = round((time.perf_counter() - started) * 1000, 2)
                prompt_tokens = int(raw.get("prompt_tokens", 0))
                completion_tokens = int(raw.get("completion_tokens", 0))
                total_tokens = int(raw.get("total_tokens", prompt_tokens + completion_tokens))
                if total_tokens <= 0:
                    total_tokens = prompt_tokens + completion_tokens
                cost = self.estimate_cost(prompt_tokens, completion_tokens)
        except Exception as exc:
            elapsed = round((time.perf_counter() - started) * 1000, 2)
            safe_error = self._safe_error(exc)
            if trace is not None and span_id:
                trace.finish_span(
                    span_id,
                    status="error",
                    error=safe_error,
                    root_cause=getattr(exc, "root_cause", "tool_failure"),
                    duration_ms=elapsed,
                )
            if self.store and self.mode == "agnes":
                AlertService(self.store).trigger(
                    alert_type="tool_failure",
                    severity="high",
                    message=f"Agnes model call failed: {type(exc).__name__}",
                    case_id=case_id,
                    trace_id=trace.id if trace else None,
                    span_id=span_id,
                    root_cause=getattr(exc, "root_cause", "tool_failure"),
                    detail={"model": self.model_name, "error_type": type(exc).__name__},
                )
            if isinstance(exc, ModelGatewayError):
                raise
            raise ModelUnavailableError(safe_error, retryable=self._is_retryable(exc)) from exc

        tool_calls = list(raw.get("tool_calls") or [])
        response = ModelResponse(
            content=str(raw.get("content") or ""),
            tool_calls=tool_calls,
            model=self.model,
            mode=self.mode,
            latency_ms=round(latency_ms, 2),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            estimated_cost_usd=cost,
            cost_basis=self.cost_basis,
            finish_reason=raw.get("finish_reason"),
            function_calling_supported=self.mode == "agnes",
        )
        if trace is not None and span_id:
            trace.finish_span(
                span_id,
                status="ok",
                output_summary={
                    "tool_calls": [
                        {"name": item.get("name"), "arguments": item.get("arguments")}
                        for item in tool_calls
                    ],
                    "content_summary": redact_text(response.content, limit=220),
                    "finish_reason": response.finish_reason,
                },
                tokens=response.total_tokens,
                cost_usd=response.estimated_cost_usd,
                duration_ms=response.latency_ms,
            )
        return response

    def run_tool_loop(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]],
        tool_executor: Callable[[str, dict[str, Any]], dict[str, Any]],
        max_rounds: int = 4,
        final_tool_name: str | None = None,
        tool_choice: Any = None,
        trace: TraceBuilder | None = None,
        parent_span_id: str | None = None,
        agent: str = "coordinator",
        case_id: str | None = None,
    ) -> ToolLoopResult:
        started = time.perf_counter()
        working_messages = [dict(item) for item in messages]
        available_tools = [dict(item) for item in tools]
        result = ToolLoopResult(output=None, output_format="none")
        seen_calls: set[str] = set()

        for round_index in range(max(1, max_rounds)):
            result.rounds = round_index + 1
            response = self.complete(
                working_messages,
                tools=available_tools,
                tool_choice=tool_choice,
                trace=trace,
                parent_span_id=parent_span_id,
                agent=agent,
                case_id=case_id,
            )
            result.responses.append(response)
            result.total_tokens += response.total_tokens
            result.cost_usd += response.estimated_cost_usd
            result.raw_text = response.content
            if not response.tool_calls:
                parsed = _parse_json_object(response.content)
                if parsed is not None:
                    result.output = parsed
                    result.output_format = "json"
                    result.stop_reason = "completed"
                else:
                    result.stop_reason = "no_valid_json"
                    result.errors.append("Model returned no tool call and no valid JSON object")
                break

            assistant_tool_calls = []
            tool_result_messages = []
            for call in response.tool_calls:
                call_id = str(call.get("id") or f"call_{round_index}_{len(result.tool_calls)}")
                name = str(call.get("name") or "")
                arguments = call.get("arguments")
                if not isinstance(arguments, dict):
                    arguments = {}
                recorded_call = {
                    "id": call_id,
                    "name": name,
                    "arguments": arguments,
                    "round": round_index + 1,
                }
                result.tool_calls.append(recorded_call)
                assistant_tool_calls.append(
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps(arguments, ensure_ascii=False, sort_keys=True),
                        },
                    }
                )
                if call.get("argument_error"):
                    result.errors.append(str(call["argument_error"]))
                    tool_result_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "name": name,
                            "content": json.dumps(
                                {"error": call["argument_error"], "retryable": True}
                            ),
                        }
                    )
                    continue
                if final_tool_name and name == final_tool_name:
                    result.output = arguments
                    result.output_format = "function_call"
                    result.stop_reason = "final_function_call"
                    break
                fingerprint = canonical_hash({"name": name, "arguments": arguments})
                if fingerprint in seen_calls:
                    result.errors.append(f"Loop detected: repeated tool call '{name}'")
                    result.stop_reason = "loop_detected"
                    tool_result_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "name": name,
                            "content": json.dumps(
                                {"error": "Duplicate tool call stopped by loop guard", "stop": True}
                            ),
                        }
                    )
                    break
                seen_calls.add(fingerprint)
                try:
                    tool_result = tool_executor(name, arguments)
                except Exception as exc:
                    result.errors.append(f"Executor error for {name}: {type(exc).__name__}")
                    tool_result = {
                        "error": redact_text(f"{type(exc).__name__}: {exc}", limit=240),
                        "ok": False,
                    }
                tool_result_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": name,
                        "content": json.dumps(tool_result, ensure_ascii=False, sort_keys=True, default=str),
                    }
                )
            if result.stop_reason in {"loop_detected", "final_function_call"}:
                break
            working_messages.append({"role": "assistant", "content": "", "tool_calls": assistant_tool_calls})
            working_messages.extend(tool_result_messages)
        else:
            result.stop_reason = "max_rounds_exceeded"
            result.errors.append(f"Tool loop exceeded {max_rounds} rounds")

        result.latency_ms = round((time.perf_counter() - started) * 1000, 2)
        return result
