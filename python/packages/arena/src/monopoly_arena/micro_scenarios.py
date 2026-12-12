from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from .paths import resolve_repo_root
from .schema_registry import validation_errors


def micro_scenarios_dir() -> Path:
    return resolve_repo_root() / "contracts" / "micro"


def _scenario_paths() -> list[Path]:
    root = micro_scenarios_dir()
    nested = root / "scenarios"
    paths = list(sorted(nested.glob("*.json"))) if nested.exists() else []
    paths.extend(path for path in sorted(root.glob("*.json")) if path.name != "micro-v1.json")
    return paths


@lru_cache(maxsize=256)
def _validated_id(text: str) -> str:
    # Content keys invalidate edits. Do not share mutable scenario trees between games.
    payload = json.loads(text)
    validate_micro_scenario(payload)
    return payload["scenario_id"]


def list_micro_scenarios() -> list[dict[str, Any]]:
    items = []
    for path in _scenario_paths():
        text = path.read_text(encoding="utf-8")
        _validated_id(text)
        items.append(json.loads(text))
    return items


def load_micro_scenario(scenario_id: str) -> dict[str, Any]:
    # Validate the entire corpus, including legacy files whose names don't match their IDs.
    selected = None
    for path in _scenario_paths():
        text = path.read_text(encoding="utf-8")
        if _validated_id(text) == scenario_id and selected is None:
            selected = text
    if selected is None:
        raise FileNotFoundError(f"Unknown micro scenario '{scenario_id}'.")
    return json.loads(selected)


def validate_micro_scenario(payload: dict[str, Any]) -> None:
    errors = validation_errors("micro_scenario.schema.json", payload)
    if errors:
        raise ValueError("; ".join(errors))
    decision_point = payload.get("decision_point", {})
    focal_player_id = payload.get("focal_player_id")
    if decision_point.get("player_id") != focal_player_id:
        raise ValueError("focal_player_id must match decision_point.player_id.")
