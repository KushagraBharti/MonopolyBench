from __future__ import annotations

import asyncio
import json
import os
import random
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Awaitable, Callable

import httpx

from monopoly_telemetry.execution_cost import generation_id_from_response, matches_generation
from monopoly_telemetry.writer_jsonl import decode_json

from .execution_policy import demo_enabled
from .player_config import normalize_provider, normalize_reasoning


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

    @property
    def generation_data(self) -> dict[str, Any] | None:
        payload = self.response_json
        if not isinstance(payload, dict):
            return None
        data = payload.get("data", payload)
        return data if isinstance(data, dict) else None

    def for_generation(self, generation_id: str) -> OpenRouterResult:
        """Retain the observation for inspection even when it cannot be used for billing."""
        if not self.ok:
            return self
        data = self.generation_data
        if not data:
            return replace(self, ok=False, error="Missing generation data", error_type="invalid_generation")
        if not matches_generation(data, generation_id):
            return replace(self, ok=False, error="Generation ID differs from request", error_type="generation_id_mismatch")
        return self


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
        if demo_enabled() and not test_mode:
            raise ValueError("Demo mode requires the local mock gateway. Start the demo container.")
        if test_mode:
            from urllib.parse import urlparse
            if urlparse(self._base_url).hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("Test mode refuses non-loopback OpenRouter hosts")
            self._api_key = "mock-only"
        self._max_retries = max_retries
        self._extra_headers = extra_headers or {}
        self._stream_callback = stream_callback
        # A host-level HTTP_PROXY must never receive a loopback demo request.
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(timeout_s), trust_env=not test_mode)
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
            payload["reasoning"] = normalize_reasoning(reasoning)
        if provider is not None:
            payload["provider"] = normalize_provider(provider)
        if self._stream_callback is not None:
            payload["stream"] = True
        payload_text = json.dumps(payload, separators=(",", ":"), ensure_ascii=True)

        if not self._api_key:
            return OpenRouterResult(False, None, None, "OPENROUTER_API_KEY not set", "no_api_key", None, payload_text)

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            **self._extra_headers,
        }
        url = f"{self._base_url}/chat/completions"
        for attempt in range(self._max_retries + 1):
            response: httpx.Response | None = None
            try:
                async with self._client.stream("POST", url, headers=headers, content=payload_text) as response:
                    if self._stream_callback is not None and response.status_code < 400:
                        result = await _read_stream(response, payload_text, self._stream_callback)
                    else:
                        await response.aread()
                        result = _json_result(response, payload_text)
            except httpx.RequestError as exc:
                if response is not None:
                    # Headers already acknowledged this POST. A lost body is an unknown charge.
                    partial: dict[str, Any] = {}
                    _include_generation_header(response, partial)
                    return OpenRouterResult(False, response.status_code, partial or None,
                                            str(exc), "network_error", _request_id(response), payload_text)
                result = OpenRouterResult(False, None, None, str(exc), "network_error", None, payload_text)

            # A 200 with a provider error may have been billed. Never repeat it here.
            if attempt == self._max_retries or (
                result.status_code is not None and result.error_type not in {"http_429", "http_5xx"}
            ):
                return result
            await asyncio.sleep(self._backoff_delay(attempt))
        return OpenRouterResult(False, None, None, "OpenRouter request failed", "unknown", None, payload_text)

    async def get_models(self) -> OpenRouterResult:
        return await self._get_json(path="/models", auth_required=False)

    async def get_credits(self) -> OpenRouterResult:
        return await self._get_json(path="/credits", auth_required=True)

    async def get_generation(self, generation_id: str) -> OpenRouterResult:
        result = await self._get_json(
            path="/generation",
            auth_required=True,
            params={"id": generation_id},
        )
        return result.for_generation(generation_id)

    async def _get_json(
        self,
        *,
        path: str,
        auth_required: bool,
        params: dict[str, str] | None = None,
    ) -> OpenRouterResult:
        if auth_required and not self._api_key:
            return OpenRouterResult(False, None, None, "OPENROUTER_API_KEY not set", "no_api_key", None)
        headers = {**self._extra_headers}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            response = await self._client.get(f"{self._base_url}{path}", headers=headers, params=params)
        except httpx.RequestError as exc:
            return OpenRouterResult(False, None, None, str(exc), "network_error", None)
        return _json_result(response)

    async def aclose(self) -> None:
        await self._client.aclose()


def _request_id(response: httpx.Response) -> str | None:
    return response.headers.get("x-request-id") or response.headers.get("openrouter-request-id")


def _include_generation_header(response: httpx.Response, body: dict[str, Any]) -> None:
    generation = response.headers.get("x-generation-id")
    if generation and generation_id_from_response(body) is None:
        body["generation_id"] = generation


def _provider_error(body: dict[str, Any]) -> str | None:
    """A valid tool can precede a provider failure, even on HTTP 200."""
    choices = body.get("choices")
    for item in (body, *choices) if isinstance(choices, list) else (body,):
        if not isinstance(item, dict):
            continue
        error = item.get("error")
        if error or isinstance(error, dict):
            return str(error)
        if item.get("finish_reason") == "error" or item.get("native_finish_reason") == "error":
            return "OpenRouter reported a failed completion"
    return None


def _json_result(response: httpx.Response, payload: str | None = None) -> OpenRouterResult:
    status = response.status_code
    request_id = _request_id(response)
    error: str | None
    error_type: str | None
    try:
        data = decode_json(response.content)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        data = None
    elif payload is not None:
        _include_generation_header(response, data)

    if status >= 400:
        error = response.text.strip() or f"HTTP {status}"
        error_type = _http_error_type(status)
    elif data is None:
        error = "Invalid JSON response from OpenRouter"
        error_type = "invalid_json"
    else:
        if payload is not None and request_id is None:
            request_id = data.get("id")
        error = _provider_error(data)
        error_type = "network_error" if error else None
    return OpenRouterResult(error is None, status, data, error, error_type, request_id, payload, response.text)


async def _stream_data(response: httpx.Response) -> AsyncIterator[str]:
    # An upstream error can arrive as one JSON document before SSE starts.
    if response.headers.get("content-type", "").partition(";")[0].strip().lower() == "application/json":
        await response.aread()
        yield response.text
        return
    # SSE uses CR, LF or CRLF. Text splitlines also splits valid JSON strings at
    # U+0085, U+2028 and U+2029. Frame bytes first, including split CRLF pairs.
    pending = bytearray()
    fields: list[bytes] = []
    after_cr = False
    first = True
    async for block in response.aiter_bytes():
        if after_cr:
            block = block.removeprefix(b"\n")
        after_cr = block.endswith(b"\r")
        for part in block.splitlines(keepends=True):
            if not part.endswith((b"\r", b"\n")):
                pending.extend(part)
                continue
            line = part.rstrip(b"\r\n")
            if pending:
                line = bytes(pending) + line
                pending.clear()
            if first:
                line = line.removeprefix(b"\xef\xbb\xbf")
                first = False
            if line.startswith(b"data:"):
                fields.append(line[5:].removeprefix(b" "))
            elif not line and fields:
                data = b"\n".join(fields).strip()
                fields.clear()
                if data:
                    yield data.decode("utf-8")


async def _read_stream(
    response: httpx.Response,
    payload: str,
    callback: Callable[[dict[str, Any]], Awaitable[None]],
) -> OpenRouterResult:
    stream = _StreamingCompletionAccumulator()
    raw_chunks: list[str] = []
    finished = False
    try:
        async for data in _stream_data(response):
            if data == "[DONE]":
                finished = True
                break
            raw_chunks.append(data)
            try:
                chunk = decode_json(data)
            except (ValueError, RecursionError):
                chunk = None
            if not isinstance(chunk, dict):
                stream.malformed = True
                continue
            for event in stream.apply_chunk(chunk):
                await callback(event)
    except (httpx.RequestError, UnicodeDecodeError) as exc:
        stream.error = stream.error or str(exc)

    body = stream.to_response_json()
    _include_generation_header(response, body)
    error = error_type = None
    if not finished or stream.error:
        error = stream.error or "OpenRouter stream interrupted"
        error_type = "network_error"
    elif stream.malformed and not is_provider_refusal(body):
        error = "Invalid JSON response from OpenRouter"
        error_type = "invalid_json"
    if error:
        # Keep provider usage and the original chunks, never expose a partial action.
        del body["choices"]
    return OpenRouterResult(error is None, response.status_code, body, error, error_type,
                            _request_id(response) or body.get("id"), payload, "\n".join(raw_chunks))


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
        self.error: str | None = None
        self.malformed = False

    def apply_chunk(self, chunk: dict[str, Any]) -> list[dict[str, Any]]:
        if self._id is None:
            self._id = chunk.get("id")
        if self._model is None:
            self._model = chunk.get("model")
        if self._created is None:
            self._created = chunk.get("created")
        events: list[dict[str, Any]] = []
        self.error = self.error or _provider_error(chunk)
        self._refused = self._refused or is_provider_refusal(chunk)
        # Usage-only chunks can arrive after the last choice and before [DONE].
        for key in ("stop_reason", "stop_details", "usage", "provider", "generation_id", "openrouter_metadata", "error"):
            if chunk.get(key) is not None:
                self._metadata[key] = chunk[key]
        choices = chunk.get("choices")
        if choices is None or choices == []:
            return events
        if not isinstance(choices, list) or not isinstance(choices[0], dict):
            self.malformed = True
            return events
        choice = choices[0]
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
            index = item.get("index")
            if index is None:
                index = 0
            if isinstance(index, str):
                try:
                    index = int(index)
                except ValueError:
                    self.malformed = True
                    continue
            if type(index) is not int or index < 0:
                self.malformed = True
                continue
            current = self._tool_calls.get(index)
            if current is None:
                current = {"id": f"tool_call_{index}", "type": "function", "name": [], "arguments": []}
                self._tool_calls[index] = current
            if item.get("id"):
                current["id"] = item["id"]
            if item.get("type"):
                current["type"] = item["type"]
            function_delta = item.get("function")
            if not isinstance(function_delta, dict):
                if function_delta is not None:
                    self.malformed = True
                continue
            for key in ("name", "arguments"):
                part = function_delta.get(key)
                if part is not None and not isinstance(part, str):
                    self.malformed = True
                elif part:
                    current[key].append(part)
                    events.append({"type": f"tool_{key}_delta", "text": part})
        if not events:
            # The dashboard renders raw_delta literally. Keep provider extensions
            # while omitting framing-only deltas from the live display.
            for key, value in delta.items():
                if key == "role" and value == "assistant":
                    continue
                if key in ("content", "reasoning", "reasoning_content", "refusal", "tool_calls") and value in (None, "", []):
                    continue
                events.append({"type": "raw_delta", "text": json.dumps(delta, ensure_ascii=True)})
                break
        return events

    def to_response_json(self) -> dict[str, Any]:
        message: dict[str, Any] = {
            "role": "assistant",
            "content": "".join(self._content_parts) or None,
        }
        reasoning = "".join(self._reasoning_parts)
        if reasoning:
            message["reasoning"] = reasoning
        if self._tool_calls:
            message["tool_calls"] = [
                {"id": call["id"], "type": call["type"], "function": {
                    "name": "".join(call["name"]), "arguments": "".join(call["arguments"]),
                }}
                for _, call in sorted(self._tool_calls.items())
            ]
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
