from __future__ import annotations

from typing import Any

from .schema_registry import validation_errors


def validate_action_payload(action: dict[str, Any]) -> tuple[bool, list[str]]:
    errors = validation_errors("action.schema.json", action)
    return not errors, errors
