from __future__ import annotations

import json
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from monopoly_engine.board import normalize_space_key
from monopoly_telemetry.writer_jsonl import decode_json

from .decision_resolver import validate_decision_action
from .fixture_validation import validate_fixture_action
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


@lru_cache(maxsize=64)
def _check_args_schema(source: str) -> None:
    # The 315 legal actions in micro-v1 use just seven argument schemas.
    Draft202012Validator.check_schema(json.loads(source))


@lru_cache(maxsize=256)
def scenario_summary(source: bytes) -> dict[str, Any]:
    # Only the small projection is cached. Mutable callers always get their own copy.
    scenario = decode_json(source)
    validate_micro_scenario(scenario)
    return {
        **{key: scenario[key] for key in (
            "scenario_id", "suite_id", "category", "difficulty", "title", "description", "tags", "focal_player_id",
        )},
        "decision_type": scenario["decision_point"]["decision_type"],
        "scoring_mode": scenario["evaluation"]["scoring_mode"],
        "research_metadata": scenario.get("research_metadata"),
    }


def scenario_sources(paths: Iterable[Path]) -> dict[str, bytes]:
    sources = {}
    for path in paths:
        source = path.read_bytes()
        key = scenario_summary(source)["scenario_id"]
        if key in sources:
            raise ValueError(f"Duplicate micro scenario id '{key}'.")
        sources[key] = source
    return sources


def list_micro_scenarios() -> list[dict[str, Any]]:
    return [decode_json(source) for source in scenario_sources(_scenario_paths()).values()]


def load_micro_scenario(scenario_id: str) -> dict[str, Any]:
    selected = scenario_sources(_scenario_paths()).get(scenario_id)
    if selected is None:
        raise FileNotFoundError(f"Unknown micro scenario '{scenario_id}'.")
    return decode_json(selected)


def require_valid_reference(scenario: dict[str, Any]) -> None:
    errors = validate_fixture_action(scenario["decision_point"], scenario["reference_policy"]["action"])
    if errors:
        raise ValueError(f"Quarantined legacy fixture {scenario['scenario_id']}: {errors}")


def validate_micro_scenario(payload: dict[str, Any]) -> None:
    errors = validation_errors("micro_scenario.schema.json", payload)
    if errors:
        raise ValueError("; ".join(errors))
    decision = payload["decision_point"]
    focal_player_id = payload["focal_player_id"]
    if decision.get("player_id") != focal_player_id:
        raise ValueError(f"{payload['scenario_id']}: focal_player_id must match decision_point.player_id.")
    active_player_id = decision.get("state", {}).get("active_player_id")
    if active_player_id != focal_player_id and not payload.get("notes", {}).get("active_player_exception"):
        raise ValueError(f"{payload['scenario_id']}: active_player_id must match focal_player_id.")
    for legal in decision.get("legal_actions", []):
        if "args_schema" not in legal:
            raise ValueError(f"{payload['scenario_id']}: legal action missing args_schema.")
        try:
            _check_args_schema(json.dumps(legal["args_schema"], sort_keys=True))
        except Exception as exc:
            raise ValueError(
                f"{payload['scenario_id']}: legal action {legal.get('action')} has invalid args_schema: {exc}"
            ) from exc
    for action in [payload["reference_policy"]["action"], *payload["evaluation"].get("preferred_actions", [])]:
        action_errors = validate_decision_action(decision, action)
        semantic_errors = [err for err in action_errors if "Missing required" not in err]
        if semantic_errors:
            raise ValueError(f"{payload['scenario_id']}: reference/scored action is not legal: {semantic_errors}")
    total = sum(float(item["max_points"]) for item in payload["evaluation"]["rubric"])
    if total <= 0:
        raise ValueError(f"{payload['scenario_id']}: rubric total must be positive.")
    _validate_references(payload)


def _validate_references(payload: dict[str, Any]) -> None:
    board = payload["decision_point"]["state"]["board"]
    space_keys = {normalize_space_key(space["name"]) for space in board}
    player_ids = {player["player_id"] for player in payload["decision_point"]["state"]["players"]}
    for criterion in payload["evaluation"]["rubric"]:
        params = criterion.get("params", {})
        for key in ("space_key", "request_space_key", "offer_space_key", "property_space_key"):
            if key in params and normalize_space_key(params[key]) not in space_keys:
                raise ValueError(f"{payload['scenario_id']}: unknown space_key {params[key]}.")
        if "player_id" in params and params["player_id"] not in player_ids:
            raise ValueError(f"{payload['scenario_id']}: unknown player_id {params['player_id']}.")
