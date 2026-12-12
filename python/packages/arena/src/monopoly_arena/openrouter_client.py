from __future__ import annotations

import asyncio
import json
import os
import random
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import httpx


@dataclass(slots=True)
class OpenRouterResult:
    ok: bool
    status_code: int | None
    response_json: dict[str, Any] | None
    error: str | None
    error_type: str | None
    request_id: str | None
    request_payload_raw: str | None = None
    response_text: str | None = None
    call_id: str | None = None


async def read_openrouter_metadata(
    factory: Any, *, include_models: bool = True, timestamps: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fetch batch observations, closing only clients created for this lookup."""
    client = factory() if callable(factory) else factory

    async def snapshot(method_name: str) -> dict[str, Any]:
        data: dict[str, Any] = {"schema_version": "v1", "source": f"openrouter_{method_name}"}
        method = getattr(client, method_name, None)
        if method is None:
            data.update(status="unavailable", reason=f"client_has_no_{method_name}")
        else:
            result = await method()
            data["status"] = "ok" if getattr(result, "ok", False) else "error"
            for key in ("status_code", "request_id", "error", "error_type"):
                data[key] = getattr(result, key, None)
            data["data"] = getattr(result, "response_json", None)
        if timestamps:
            data["observed_at_utc"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        return data

    try:
        models = await snapshot("get_models") if include_models else {}
        return models, await snapshot("get_credits")
    finally:
        close = getattr(client, "aclose", None)
        if callable(factory) and close is not None:
            await close()


class OpenRouterClient:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = "https://openrouter.ai/api/v1",
        timeout_s: float = 30.0,
        max_retries: int = 0,
        extra_headers: dict[str, str] | None = None,
        stream_callback: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self._api_key = api_key or os.getenv("OPENROUTER_API_KEY")
        self._base_url = base_url.rstrip("/")
        test_mode = os.getenv("MB_TEST_MODE") == "1"
        if test_mode:
            from urllib.parse import urlparse
            if urlparse(self._base_url).hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("Test mode refuses non-loopback OpenRouter hosts")
            self._api_key = "mock-only"
        self._timeout_s = timeout_s
        self._max_retries = max_retries
        self._extra_headers = extra_headers or {}
        self._stream_callback = stream_callback
        # A host-level HTTP_PROXY must never receive a loopback demo request.
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(self._timeout_s), trust_env=not test_mode)
        self._rng = random.Random(0)

    def _backoff_delay(self, attempt: int) -> float:
        base = 0.5
        jitter = self._rng.random() * 0.1
        return base * (2**attempt) + jitter

    async def create_chat_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        parallel_tool_calls: bool | None = None,
        reasoning: dict[str, Any] | None = None,
        provider: dict[str, Any] | None = None,
    ) -> OpenRouterResult:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
        }
        if tools is not None:
            payload["tools"] = tools
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
        if parallel_tool_calls is not None:
            payload["parallel_tool_calls"] = parallel_tool_calls
        if reasoning is not None:
            payload["reasoning"] = _validate_reasoning_payload(reasoning)
        if provider is not None:
            payload["provider"] = _validate_provider_payload(provider)
        if self._stream_callback is not None:
            payload["stream"] = True
        payload_text = json.dumps(payload, separators=(",", ":"), ensure_ascii=True)

        if not self._api_key:
            return OpenRouterResult(
                ok=False,
                status_code=None,
                response_json=None,
                error="OPENROUTER_API_KEY not set",
                error_type="no_api_key",
                request_id=None,
                request_payload_raw=payload_text,
                response_text=None,
            )

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            **self._extra_headers,
        }
        url = f"{self._base_url}/chat/completions"
        if self._stream_callback is not None:
            return await self._create_streaming_chat_completion(
                url=url,
                headers=headers,
                payload_text=payload_text,
            )

        last_error: OpenRouterResult | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._client.post(url, headers=headers, content=payload_text)
                response_text = response.text
                request_id = response.headers.get("x-request-id") or response.headers.get("openrouter-request-id")
                if response.status_code >= 400:
                    status_code = response.status_code
                    error_type = _http_error_type(status_code)
                    if error_type != "http_4xx" and attempt < self._max_retries:
                        await asyncio.sleep(self._backoff_delay(attempt))
                        continue
                    error_text = response_text.strip()
                    return OpenRouterResult(
                        ok=False,
                        status_code=status_code,
                        response_json=None,
                        error=error_text or f"HTTP {status_code}",
                        error_type=error_type,
                        request_id=request_id,
                        request_payload_raw=payload_text,
                        response_text=response_text,
                    )
                try:
                    data = response.json()
                except (json.JSONDecodeError, UnicodeDecodeError):
                    data = None
                if not isinstance(data, dict):
                    return OpenRouterResult(
                        ok=False,
                        status_code=response.status_code,
                        response_json=None,
                        error="Invalid JSON response from OpenRouter",
                        error_type="invalid_json",
                        request_id=request_id,
                        request_payload_raw=payload_text,
                        response_text=response_text,
                    )
                if request_id is None:
                    request_id = data.get("id")
                return OpenRouterResult(
                    ok=True,
                    status_code=response.status_code,
                    response_json=data,
                    error=None,
                    error_type=None,
                    request_id=request_id,
                    request_payload_raw=payload_text,
                    response_text=response_text,
                )
            except (httpx.TimeoutException, httpx.RequestError) as exc:
                last_error = OpenRouterResult(
                    ok=False,
                    status_code=None,
                    response_json=None,
                    error=str(exc),
                    error_type="network_error",
                    request_id=None,
                    request_payload_raw=payload_text,
                    response_text=None,
                )
                if attempt < self._max_retries:
                    await asyncio.sleep(self._backoff_delay(attempt))
                    continue
                return last_error

        return last_error or OpenRouterResult(
            ok=False,
            status_code=None,
            response_json=None,
            error="OpenRouter request failed",
            error_type="unknown",
            request_id=None,
            request_payload_raw=payload_text,
            response_text=None,
        )

    async def _create_streaming_chat_completion(
        self,
        *,
        url: str,
        headers: dict[str, str],
        payload_text: str,
    ) -> OpenRouterResult:
        last_error: OpenRouterResult | None = None
        for attempt in range(self._max_retries + 1):
            request_id = None
            raw_chunks: list[str] = []
            try:
                async with self._client.stream("POST", url, headers=headers, content=payload_text) as response:
                    request_id = response.headers.get("x-request-id") or response.headers.get("openrouter-request-id")
                    if response.status_code >= 400:
                        response_text = await response.aread()
                        text = response_text.decode("utf-8", errors="replace")
                        error_type = _http_error_type(response.status_code)
                        if error_type != "http_4xx" and attempt < self._max_retries:
                            await asyncio.sleep(self._backoff_delay(attempt))
                            continue
                        return OpenRouterResult(
                            ok=False,
                            status_code=response.status_code,
                            response_json=None,
                            error=text.strip() or f"HTTP {response.status_code}",
                            error_type=error_type,
                            request_id=request_id,
                            request_payload_raw=payload_text,
                            response_text=text,
                        )
                    stream = _StreamingCompletionAccumulator()
                    finished = False
                    failure = None
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line.removeprefix("data:").strip()
                        if not data:
                            continue
                        if data == "[DONE]":
                            finished = True
                            break
                        raw_chunks.append(data)
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError:
                            stream.malformed = True
                            continue
                        if not isinstance(chunk, dict):
                            stream.malformed = True
                            continue
                        if chunk.get("error"):
                            failure = str(chunk["error"])
                        events = stream.apply_chunk(chunk)
                        for event in events:
                            await self._emit_stream_event(event)
                    response_json = stream.to_response_json()
                    if not finished or failure or stream.failed:
                        # A complete-looking delta can precede a disconnect or provider error.
                        # Do not spend a corrective retry on an unknown transport outcome.
                        return OpenRouterResult(False, response.status_code, None,
                            failure or "OpenRouter stream interrupted", "network_error",
                            request_id or response_json.get("id"), payload_text, "\n".join(raw_chunks))
                    if stream.malformed and not is_provider_refusal(response_json):
                        return OpenRouterResult(False, response.status_code, None,
                            "Invalid JSON response from OpenRouter", "invalid_json",
                            request_id or response_json.get("id"), payload_text, "\n".join(raw_chunks))
                    return OpenRouterResult(
                        ok=True,
                        status_code=response.status_code,
                        response_json=response_json,
                        error=None,
                        error_type=None,
                        request_id=request_id or response_json.get("id"),
                        request_payload_raw=payload_text,
                        response_text="\n".join(raw_chunks),
                    )
            except (httpx.TimeoutException, httpx.RequestError) as exc:
                last_error = OpenRouterResult(
                    ok=False,
                    status_code=None,
                    response_json=None,
                    error=str(exc),
                    error_type="network_error",
                    request_id=request_id,
                    request_payload_raw=payload_text,
                    response_text="\n".join(raw_chunks) or None,
                )
                if attempt < self._max_retries:
                    await asyncio.sleep(self._backoff_delay(attempt))
                    continue
                return last_error

        return last_error or OpenRouterResult(
            ok=False,
            status_code=None,
            response_json=None,
            error="OpenRouter streaming request failed",
            error_type="unknown",
            request_id=None,
            request_payload_raw=payload_text,
            response_text=None,
        )

    async def get_models(self) -> OpenRouterResult:
        return await self._get_json(path="/models", auth_required=False)

    async def get_credits(self) -> OpenRouterResult:
        return await self._get_json(path="/credits", auth_required=True)

    async def get_generation(self, generation_id: str) -> OpenRouterResult:
        return await self._get_json(
            path="/generation",
            auth_required=True,
            params={"id": generation_id},
        )

    async def _get_json(
        self,
        *,
        path: str,
        auth_required: bool,
        params: dict[str, str] | None = None,
    ) -> OpenRouterResult:
        if auth_required and not self._api_key:
            return OpenRouterResult(
                ok=False,
                status_code=None,
                response_json=None,
                error="OPENROUTER_API_KEY not set",
                error_type="no_api_key",
                request_id=None,
                request_payload_raw=None,
                response_text=None,
            )
        headers = {**self._extra_headers}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        url = f"{self._base_url}{path}"
        try:
            response = await self._client.get(url, headers=headers, params=params)
        except (httpx.TimeoutException, httpx.RequestError) as exc:
            return OpenRouterResult(
                ok=False,
                status_code=None,
                response_json=None,
                error=str(exc),
                error_type="network_error",
                request_id=None,
                request_payload_raw=None,
                response_text=None,
            )
        response_text = response.text
        request_id = response.headers.get("x-request-id") or response.headers.get("openrouter-request-id")
        if response.status_code >= 400:
            return OpenRouterResult(
                ok=False,
                status_code=response.status_code,
                response_json=None,
                error=response_text.strip() or f"HTTP {response.status_code}",
                error_type=_http_error_type(response.status_code),
                request_id=request_id,
                request_payload_raw=None,
                response_text=response_text,
            )
        try:
            data = response.json()
        except json.JSONDecodeError:
            return OpenRouterResult(
                ok=False,
                status_code=response.status_code,
                response_json=None,
                error="Invalid JSON response from OpenRouter",
                error_type="invalid_json",
                request_id=request_id,
                request_payload_raw=None,
                response_text=response_text,
            )
        return OpenRouterResult(
            ok=True,
            status_code=response.status_code,
            response_json=data,
            error=None,
            error_type=None,
            request_id=request_id,
            request_payload_raw=None,
            response_text=response_text,
        )

    async def _emit_stream_event(self, event: dict[str, Any]) -> None:
        if self._stream_callback is not None:
            await self._stream_callback(event)

    async def aclose(self) -> None:
        await self._client.aclose()


def _validate_reasoning_payload(reasoning: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(reasoning, dict):
        raise ValueError("OpenRouter reasoning must be an object.")
    allowed_keys = {"effort"}
    extra_keys = sorted(str(key) for key in reasoning if key not in allowed_keys)
    if extra_keys:
        raise ValueError(
            "OpenRouter reasoning config supports effort only; token budget controls are not allowed: "
            + ", ".join(extra_keys)
        )
    effort = reasoning.get("effort")
    if effort not in {"low", "medium", "high"}:
        raise ValueError("OpenRouter reasoning.effort must be one of: low, medium, high.")
    return {"effort": effort}


def _validate_provider_payload(provider: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(provider, dict):
        raise ValueError("OpenRouter provider must be an object.")
    allowed_keys = {"only", "order", "allow_fallbacks", "require_parameters"}
    extra_keys = sorted(str(key) for key in provider if key not in allowed_keys)
    if extra_keys:
        raise ValueError(f"OpenRouter provider supports only routing controls: {', '.join(extra_keys)}.")
    payload: dict[str, Any] = {}
    for key in ("only", "order"):
        value = provider.get(key)
        if value is None:
            continue
        if not isinstance(value, list) or not value or not all(isinstance(item, str) and item for item in value):
            raise ValueError(f"OpenRouter provider.{key} must be a non-empty string list.")
        payload[key] = list(value)
    for key in ("allow_fallbacks", "require_parameters"):
        value = provider.get(key)
        if value is None:
            continue
        if not isinstance(value, bool):
            raise ValueError(f"OpenRouter provider.{key} must be a boolean.")
        payload[key] = value
    return payload


def _http_error_type(status_code: int) -> str:
    if status_code == 429:
        return "http_429"
    if 500 <= status_code < 600:
        return "http_5xx"
    return "http_4xx"


def is_provider_refusal(response: dict[str, Any]) -> bool:
    """Recognize explicit provider signals, never infer refusal from prose."""
    if response.get("stop_reason") == "refusal":
        return True
    details = response.get("stop_details")
    if isinstance(details, dict) and details.get("type") == "refusal":
        return True
    choices = response.get("choices")
    if not isinstance(choices, list):
        return False
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        if (choice.get("finish_reason") in ("content_filter", "refusal")
                or choice.get("native_finish_reason") == "refusal"):
            return True
        message = choice.get("message") or choice.get("delta") or {}
        if isinstance(message, dict) and message.get("refusal"):
            return True
    return False


class _StreamingCompletionAccumulator:
    def __init__(self) -> None:
        # HTTP request IDs and provider generation IDs have different lifetimes.
        self._id: str | None = None
        self._metadata: dict[str, Any] = {}
        self._model: str | None = None
        self._created: int | None = None
        self._content_parts: list[str] = []
        self._reasoning_parts: list[str] = []
        self._tool_calls: dict[int, dict[str, Any]] = {}
        self._finish_reason: str | None = None
        self._native_finish_reason: str | None = None
        self._refusal_parts: list[str] = []
        self._refused = False
        self.failed = False
        self.malformed = False

    def apply_chunk(self, chunk: dict[str, Any]) -> list[dict[str, Any]]:
        if self._id is None:
            self._id = chunk.get("id")
        if self._model is None:
            self._model = chunk.get("model")
        if self._created is None:
            self._created = chunk.get("created")
        events: list[dict[str, Any]] = []
        self._refused = self._refused or is_provider_refusal(chunk)
        # Usage-only chunks can arrive after the last choice and before [DONE].
        for key in ("stop_reason", "stop_details", "usage", "provider", "generation_id", "openrouter_metadata"):
            if chunk.get(key) is not None:
                self._metadata[key] = chunk[key]
        choices = chunk.get("choices")
        if choices is None or choices == []:
            return events
        if not isinstance(choices, list) or not isinstance(choices[0], dict):
            self.malformed = True
            return events
        choice = choices[0]
        if choice.get("error") or choice.get("finish_reason") == "error":
            self.failed = True
        delta = choice.get("delta")
        if delta is None:
            delta = {}
        if not isinstance(delta, dict):
            self.malformed = True
            return events
        if choice.get("finish_reason") is not None:
            self._finish_reason = choice.get("finish_reason")
        if choice.get("native_finish_reason") is not None:
            self._native_finish_reason = choice.get("native_finish_reason")
        refusal = delta.get("refusal")
        if isinstance(refusal, str) and refusal:
            self._refusal_parts.append(refusal)
        reasoning = delta.get("reasoning") or delta.get("reasoning_content")
        if isinstance(reasoning, str) and reasoning:
            self._reasoning_parts.append(reasoning)
            events.append({"type": "reasoning_delta", "text": reasoning})
        content = delta.get("content")
        if isinstance(content, str) and content:
            self._content_parts.append(content)
            events.append({"type": "content_delta", "text": content})
        tools = delta.get("tool_calls")
        if tools is not None and not isinstance(tools, list):
            self.malformed = True
            return events
        for item in tools or []:
            if not isinstance(item, dict):
                self.malformed = True
                continue
            try:
                index = int(item.get("index") or 0)
            except (ValueError, TypeError, OverflowError):
                self.malformed = True
                continue
            current = self._tool_calls.setdefault(
                index,
                {
                    "id": item.get("id") or f"tool_call_{index}",
                    "type": item.get("type") or "function",
                    "function": {"name": "", "arguments": ""},
                },
            )
            if item.get("id"):
                current["id"] = item["id"]
            if item.get("type"):
                current["type"] = item["type"]
            function_delta = item.get("function")
            if not isinstance(function_delta, dict):
                if function_delta is not None:
                    self.malformed = True
                continue
            function = current.setdefault("function", {"name": "", "arguments": ""})
            name = function_delta.get("name")
            if isinstance(name, str) and name:
                function["name"] = f"{function.get('name', '')}{name}"
                events.append({"type": "tool_name_delta", "text": name})
            arguments = function_delta.get("arguments")
            if isinstance(arguments, str) and arguments:
                function["arguments"] = f"{function.get('arguments', '')}{arguments}"
                events.append({"type": "tool_arguments_delta", "text": arguments})
        return events or [{"type": "raw_delta", "text": json.dumps(delta, ensure_ascii=True)}]

    def to_response_json(self) -> dict[str, Any]:
        message: dict[str, Any] = {
            "role": "assistant",
            "content": "".join(self._content_parts) or None,
        }
        reasoning = "".join(self._reasoning_parts)
        if reasoning:
            message["reasoning"] = reasoning
        if self._tool_calls:
            message["tool_calls"] = [self._tool_calls[index] for index in sorted(self._tool_calls)]
        if self._refusal_parts:
            message["refusal"] = "".join(self._refusal_parts)
        choice: dict[str, Any] = {
            "index": 0,
            "message": message,
            "finish_reason": "content_filter" if self._refused else self._finish_reason,
        }
        if self._native_finish_reason is not None:
            choice["native_finish_reason"] = self._native_finish_reason
        return {
            "id": self._id,
            "object": "chat.completion",
            "created": self._created,
            "model": self._model,
            "choices": [choice],
            **self._metadata,
        }
