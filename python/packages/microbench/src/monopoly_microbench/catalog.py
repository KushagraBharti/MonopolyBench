from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from monopoly_arena.decision_resolver import validate_decision_action
from monopoly_arena.fixture_validation import validate_fixture_action
from monopoly_arena.schema_registry import validation_errors
from monopoly_engine.board import normalize_space_key

from .paths import scenarios_dir, suites_dir


@lru_cache(maxsize=64)
def _check_args_schema(source: str) -> None:
    # The 315 legal actions in micro-v1 use just seven argument schemas.
    Draft202012Validator.check_schema(json.loads(source))


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=256)
def _validated_summary(source: bytes) -> dict[str, Any]:
    # Only the small projection is cached. Mutable callers always get their own copy.
    scenario = json.loads(source)
    validate_scenario(scenario)
    return {
        **{key: scenario[key] for key in (
            "scenario_id", "suite_id", "category", "difficulty", "title", "description", "tags", "focal_player_id",
        )},
        "decision_type": scenario["decision_point"]["decision_type"],
        "scoring_mode": scenario["evaluation"]["scoring_mode"],
        "research_metadata": scenario.get("research_metadata"),
    }


class ScenarioCatalog:
    """One validated snapshot per request, batch preflight or research report."""

    def __init__(self) -> None:
        self.sources: dict[str, bytes] = {}
        for path in sorted(scenarios_dir().glob("*.json")):
            source = path.read_bytes()
            scenario_id = _validated_summary(source)["scenario_id"]
            if scenario_id in self.sources:
                raise ValueError(f"Duplicate micro scenario id '{scenario_id}'.")
            self.sources[scenario_id] = source

    @cached_property
    def suites(self) -> list[dict[str, Any]]:
        suites = [_load_json(path) for path in sorted(suites_dir().glob("*.json"))]
        for suite in suites:
            validate_suite(suite, catalog=self)
        return suites

    def suite(self, suite_id: str | None = None) -> dict[str, Any]:
        target = suite_id or "micro-v1"
        for suite in self.suites:
            if suite["suite_id"] == target:
                return suite
        raise FileNotFoundError(f"Unknown micro suite '{target}'.")

    def summaries(self, suite_id: str | None = None) -> list[dict[str, Any]]:
        selected = set(self.suite(suite_id)["scenario_ids"]) if suite_id else None
        return [
            deepcopy(_validated_summary(source)) for scenario_id, source in self.sources.items()
            if selected is None or scenario_id in selected
        ]


def list_scenarios() -> list[dict[str, Any]]:
    return [json.loads(source) for source in ScenarioCatalog().sources.values()]


def list_scenario_summaries(*, suite_id: str | None = None) -> list[dict[str, Any]]:
    return ScenarioCatalog().summaries(suite_id)


def load_scenario(scenario_id: str) -> dict[str, Any]:
    source = ScenarioCatalog().sources.get(scenario_id)
    if source is None:
        raise FileNotFoundError(f"Unknown micro scenario '{scenario_id}'.")
    return json.loads(source)


def preflight_selection(scenario_ids: list[str], *, catalog: ScenarioCatalog | None = None) -> dict[str, bytes]:
    """Pin the exact inputs screened before the first model call in a batch."""
    sources = (catalog or ScenarioCatalog()).sources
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
    return ScenarioCatalog().suites


def get_suite(suite_id: str | None = None) -> dict[str, Any]:
    return ScenarioCatalog().suite(suite_id)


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


def validate_suite(payload: dict[str, Any], *, catalog: ScenarioCatalog | None = None) -> None:
    errors = validation_errors("micro_suite.schema.json", payload)
    if errors:
        raise ValueError("; ".join(errors))
    scenario_ids = payload["scenario_ids"]
    if len(set(scenario_ids)) != len(scenario_ids):
        raise ValueError(f"{payload['suite_id']}: duplicate scenario ids.")
    scenarios = (catalog or ScenarioCatalog()).sources
    missing = [scenario_id for scenario_id in scenario_ids if scenario_id not in scenarios]
    if missing:
        raise ValueError(f"{payload['suite_id']}: missing scenarios: {missing[:5]}")
    counts = Counter(_validated_summary(scenarios[scenario_id])["category"] for scenario_id in scenario_ids)
    for category, meta in payload["categories"].items():
        target = int(meta["target_count"])
        if counts[category] != target:
            raise ValueError(
                f"{payload['suite_id']}: category {category} expected {target}, found {counts[category]}."
            )


def validate_all() -> dict[str, Any]:
    catalog = ScenarioCatalog()
    return {"scenario_count": len(catalog.sources), "suite_count": len(catalog.suites)}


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
