from __future__ import annotations

import json
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from monopoly_arena.decision_resolver import validate_decision_action
from monopoly_arena.fixture_validation import validate_fixture_action
from monopoly_arena.schema_registry import validation_errors

from .paths import scenarios_dir, suites_dir


@lru_cache(maxsize=64)
def _check_args_schema(source: str) -> None:
    # The 315 legal actions in micro-v1 use just seven argument schemas.
    Draft202012Validator.check_schema(json.loads(source))


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=256)
def _validated_identity(source: bytes) -> tuple[str, str]:
    # Cache validation by exact contents, never by filename or mutable fixture.
    scenario = json.loads(source)
    validate_scenario(scenario)
    return scenario["scenario_id"], scenario["category"]


def _scenario_sources() -> dict[str, bytes]:
    sources = {}
    for path in sorted(scenarios_dir().glob("*.json")):
        source = path.read_bytes()
        scenario_id, _ = _validated_identity(source)
        if scenario_id in sources:
            raise ValueError(f"Duplicate micro scenario id '{scenario_id}'.")
        sources[scenario_id] = source
    return sources


def list_scenarios() -> list[dict[str, Any]]:
    return [json.loads(source) for source in _scenario_sources().values()]


def list_scenario_summaries(*, suite_id: str | None = None) -> list[dict[str, Any]]:
    suite_ids = set(get_suite(suite_id)["scenario_ids"]) if suite_id else None
    summaries: list[dict[str, Any]] = []
    for scenario in list_scenarios():
        if suite_ids is not None and scenario["scenario_id"] not in suite_ids:
            continue
        decision = scenario["decision_point"]
        summaries.append(
            {
                "scenario_id": scenario["scenario_id"],
                "suite_id": scenario["suite_id"],
                "category": scenario["category"],
                "difficulty": scenario["difficulty"],
                "title": scenario["title"],
                "description": scenario["description"],
                "tags": scenario["tags"],
                "focal_player_id": scenario["focal_player_id"],
                "decision_type": decision["decision_type"],
                "scoring_mode": scenario["evaluation"]["scoring_mode"],
                "research_metadata": scenario.get("research_metadata"),
            }
        )
    return summaries


def load_scenario(scenario_id: str) -> dict[str, Any]:
    source = _scenario_sources().get(scenario_id)
    if source is None:
        raise FileNotFoundError(f"Unknown micro scenario '{scenario_id}'.")
    return json.loads(source)


def preflight_selection(scenario_ids: list[str]) -> dict[str, bytes]:
    """Pin the exact inputs screened before the first model call in a batch."""
    sources = _scenario_sources()
    selected = {}
    failures = {}
    for scenario_id in dict.fromkeys(scenario_ids):
        if scenario_id not in sources:
            failures[scenario_id] = ["Unknown fixture"]
            continue
        scenario = json.loads(sources[scenario_id])
        errors = validate_fixture_action(scenario["decision_point"], scenario["reference_policy"]["action"])
        if errors:
            failures[scenario_id] = errors
        else:
            selected[scenario_id] = sources[scenario_id]
    if failures:
        raise ValueError(f"Quarantined/invalid fixture selection; no model calls were made: {failures}")
    return selected


def list_suites() -> list[dict[str, Any]]:
    suites = [_load_json(path) for path in sorted(suites_dir().glob("*.json"))]
    for suite in suites:
        validate_suite(suite)
    return suites


def get_suite(suite_id: str | None = None) -> dict[str, Any]:
    target = suite_id or "micro-v1"
    for suite in list_suites():
        if suite["suite_id"] == target:
            return suite
    raise FileNotFoundError(f"Unknown micro suite '{target}'.")


def validate_scenario(payload: dict[str, Any]) -> None:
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


def validate_suite(payload: dict[str, Any]) -> None:
    errors = validation_errors("micro_suite.schema.json", payload)
    if errors:
        raise ValueError("; ".join(errors))
    scenario_ids = payload["scenario_ids"]
    if len(set(scenario_ids)) != len(scenario_ids):
        raise ValueError(f"{payload['suite_id']}: duplicate scenario ids.")
    scenarios = _scenario_sources()
    missing = [scenario_id for scenario_id in scenario_ids if scenario_id not in scenarios]
    if missing:
        raise ValueError(f"{payload['suite_id']}: missing scenarios: {missing[:5]}")
    counts = Counter(_validated_identity(scenarios[scenario_id])[1] for scenario_id in scenario_ids)
    for category, meta in payload["categories"].items():
        target = int(meta["target_count"])
        if counts[category] != target:
            raise ValueError(
                f"{payload['suite_id']}: category {category} expected {target}, found {counts[category]}."
            )


def validate_all() -> dict[str, Any]:
    scenarios = _scenario_sources()
    suites = list_suites()
    return {"scenario_count": len(scenarios), "suite_count": len(suites)}


def _validate_references(payload: dict[str, Any]) -> None:
    board = payload["decision_point"]["state"]["board"]
    space_keys = {space.get("name", "").replace(" ", "_").replace(".", "").upper() for space in board}
    player_ids = {player["player_id"] for player in payload["decision_point"]["state"]["players"]}
    for criterion in payload["evaluation"]["rubric"]:
        params = criterion.get("params", {})
        for key in ("space_key", "request_space_key", "offer_space_key", "property_space_key"):
            if key in params and params[key] not in space_keys:
                raise ValueError(f"{payload['scenario_id']}: unknown space_key {params[key]}.")
        if "player_id" in params and params["player_id"] not in player_ids:
            raise ValueError(f"{payload['scenario_id']}: unknown player_id {params['player_id']}.")
