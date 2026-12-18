"""Text-only OpenRouter transport for the archived one-action financing task.

The live game gateway, chat tools and its corrective retry policy are separate.
"""
from __future__ import annotations

import json
import os
from typing import Any

import httpx

API = "https://openrouter.ai/api/v1"
OUTPUT_CAP = 2048
SYSTEM = (
    "You are managing a Monopoly financing decision. Follow the instructions in the portfolio. "
    "Return exactly one action ID from legal_actions. Do not add other text."
)


def request_bytes(route: dict[str, Any], view: dict[str, Any]) -> bytes:
    """Preserve both insertion order and the exact compact JSON of the earlier study."""
    body = {
        "model": route["model"],
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": json.dumps(view, separators=(",", ":"), allow_nan=False)},
        ],
        "provider": {
            "only": [route["endpoint"]],
            "allow_fallbacks": False,
            "require_parameters": True,
            "max_price": {"prompt": route["prompt"], "completion": route["completion"]},
        },
        "max_tokens": OUTPUT_CAP,
        "usage": {"include": True},
    }
    return json.dumps(body, separators=(",", ":"), allow_nan=False).encode()


def generation_failed(payload: dict[str, Any]) -> bool:
    """OpenRouter can report a generation error alongside partial content on HTTP 200."""
    choices = payload.get("choices")
    if payload.get("error") is not None:
        return True
    return isinstance(choices, list) and any(
        choice.get("error") is not None
        or choice.get("finish_reason") == "error"
        or choice.get("native_finish_reason") == "error"
        for choice in choices if isinstance(choice, dict)
    )


def parse_choice(payload: dict[str, Any], menu: list[str]) -> tuple[str | None, str]:
    if generation_failed(payload):
        return None, "transport"
    choices = payload.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return None, "invalid_response"
    choice = choices[0]
    message = choice.get("message")
    details = payload.get("stop_details")
    if (choice.get("finish_reason") in ("content_filter", "refusal") or choice.get("native_finish_reason") == "refusal"
            or payload.get("stop_reason") == "refusal" or (isinstance(details, dict) and details.get("type") == "refusal")
            or (isinstance(message, dict) and message.get("refusal"))):
        return None, "refusal"
    if choice.get("finish_reason") != "stop":
        return None, "incomplete_response"
    if not isinstance(message, dict) or message.get("tool_calls") or message.get("function_call"):
        return None, "invalid_response"
    content = message.get("content")
    action = content.strip() if isinstance(content, str) else None
    return (action, "ok") if action in menu else (None, "invalid_action")


def client() -> httpx.Client:
    if os.environ.get("MB_TEST_MODE"):
        raise RuntimeError("Test mode forbids the financing gateway")
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise RuntimeError("Set OPENROUTER_API_KEY explicitly")
    return httpx.Client(
        base_url=API + "/",
        headers={"Authorization": f"Bearer {key}", "Accept-Encoding": "identity"},
        timeout=httpx.Timeout(900, connect=15),
        follow_redirects=False,
        trust_env=False,
    )


def endpoints(session: httpx.Client, model: str) -> tuple[int, bytes, str | None]:
    """Retain status and body even when the read-only price lookup fails."""
    try:
        response = session.get(f"models/{model}/endpoints")
        return response.status_code, response.content, None
    except httpx.HTTPError as exc:
        return 0, b"", type(exc).__name__


def complete(session: httpx.Client, body: bytes) -> tuple[int, bytes, str | None]:
    """One physical POST. A missing response leaves the full reservation held."""
    try:
        response = session.post("chat/completions", content=body, headers={"Content-Type": "application/json"})
        return response.status_code, response.content, None
    except httpx.HTTPError as exc:
        return 0, b"", type(exc).__name__
