from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from functools import cached_property
from pathlib import Path
from typing import Any

from monopoly_arena.micro_scenarios import scenario_sources, scenario_summary, validate_micro_scenario
from monopoly_arena.fixture_validation import validate_fixture_action
from monopoly_arena.schema_registry import validation_errors

from .paths import scenarios_dir, suites_dir

validate_scenario = validate_micro_scenario


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


class ScenarioCatalog:
    """One validated snapshot per request, batch preflight or research report."""

    def __init__(self) -> None:
        self.sources = scenario_sources(sorted(scenarios_dir().glob("*.json")))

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
            deepcopy(scenario_summary(source)) for scenario_id, source in self.sources.items()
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
    counts = Counter(scenario_summary(scenarios[scenario_id])["category"] for scenario_id in scenario_ids)
    for category, meta in payload["categories"].items():
        target = int(meta["target_count"])
        if counts[category] != target:
            raise ValueError(
                f"{payload['suite_id']}: category {category} expected {target}, found {counts[category]}."
            )


def validate_all() -> dict[str, Any]:
    catalog = ScenarioCatalog()
    return {"scenario_count": len(catalog.sources), "suite_count": len(catalog.suites)}
