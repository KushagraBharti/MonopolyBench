from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from jsonschema.exceptions import ValidationError

from .paths import resolve_repo_root, resolve_repo_path
from .schema_registry import schema_validator


SEED_REGISTRY_PATH = "contracts/research/monopoly_long_v1_seed_registry.json"
MODEL_ROSTER_REGISTRY_PATH = "contracts/research/monopoly_long_v1_model_rosters.json"
RESEARCH_SCHEMA_ID = "research_registry.schema.json"
EXPECTED_LONG_HORIZON_PLAYERS = 4


def research_dir() -> Path:
    return resolve_repo_root() / "contracts" / "research"


def load_seed_registry(path: Path | str | None = None) -> dict[str, Any]:
    payload = _read_json(resolve_repo_path(str(path)) if path is not None else resolve_repo_path(SEED_REGISTRY_PATH))
    validate_seed_registry(payload)
    return payload


def reserved_seeds() -> set[int]:
    """Nonzero v1 draws must exclude prior observations even on a fresh server."""
    cohorts = load_seed_registry()["cohorts"].values()
    history = _read_json(research_dir() / "seed_exclusions.json")
    _validate_schema(history, f"{RESEARCH_SCHEMA_ID}#/$defs/seedExclusions")
    reserved = {entry["seed"] for cohort in cohorts for entry in cohort["seeds"]}
    reserved.update(seed for group in history["groups"].values() for seed in group)
    reserved.add(0)
    return reserved


def load_model_roster_registry(path: Path | str | None = None) -> dict[str, Any]:
    payload = _read_json(
        resolve_repo_path(str(path)) if path is not None else resolve_repo_path(MODEL_ROSTER_REGISTRY_PATH)
    )
    validate_model_roster_registry(payload)
    return payload


def validate_seed_registry(payload: dict[str, Any]) -> None:
    _validate_schema(payload, f"{RESEARCH_SCHEMA_ID}#/$defs/seedRegistry")
    cohorts = payload["cohorts"]
    for cohort_key, cohort in cohorts.items():
        cohort_id = cohort["cohort_id"]
        if cohort_key != cohort_id:
            raise ValueError(f"Seed cohort key '{cohort_key}' does not match cohort_id '{cohort_id}'.")
        seen: set[int] = set()
        for entry in cohort["seeds"]:
            # JSON Schema accepts integral floats. The engine requires integer seeds.
            seed = entry["seed"]
            if not isinstance(seed, int):
                raise ValueError(f"Seed cohort '{cohort_key}' contains a non-integer seed.")
            if seed in seen:
                raise ValueError(f"Seed cohort '{cohort_key}' contains duplicate seed {seed}.")
            seen.add(seed)
        for source_cohort in cohort.get("source_cohorts", []):
            if source_cohort not in cohorts:
                raise ValueError(
                    f"Seed cohort '{cohort_key}' references unknown source cohort '{source_cohort}'."
                )


def validate_model_roster_registry(payload: dict[str, Any]) -> None:
    _validate_schema(payload, f"{RESEARCH_SCHEMA_ID}#/$defs/modelRosterRegistry")
    actors = payload["actors"]
    rosters = payload["rosters"]
    for actor_key, actor in actors.items():
        actor_id = actor["actor_id"]
        if actor_key != actor_id:
            raise ValueError(f"Actor key '{actor_key}' does not match actor_id '{actor_id}'.")
        actor_type = actor.get("actor_type")
        if actor_type == "llm" and not actor.get("openrouter_model_id"):
            raise ValueError(f"LLM actor '{actor_key}' must define openrouter_model_id.")
        if actor_type == "baseline" and not actor.get("baseline_id"):
            raise ValueError(f"Baseline actor '{actor_key}' must define baseline_id.")
    for roster_key, roster in rosters.items():
        roster_id = roster["roster_id"]
        if roster_key != roster_id:
            raise ValueError(f"Roster key '{roster_key}' does not match roster_id '{roster_id}'.")
        actor_ids = roster["actor_ids"]
        if len(actor_ids) != EXPECTED_LONG_HORIZON_PLAYERS:
            raise ValueError(
                f"Roster '{roster_key}' must define exactly {EXPECTED_LONG_HORIZON_PLAYERS} actors."
            )
        for actor_id in actor_ids:
            if actor_id not in actors:
                raise ValueError(f"Roster '{roster_key}' references unknown actor '{actor_id}'.")


def validate_campaign_config(payload: dict[str, Any]) -> None:
    definition = "campaignConfigV2" if payload.get("campaign_config_version") == "long_horizon_campaign_config_v2" else "campaignConfig"
    _validate_schema(payload, f"{RESEARCH_SCHEMA_ID}#/$defs/{definition}")


def get_seed_cohort(
    cohort_id: str,
    registry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if registry is None:
        registry = load_seed_registry()
    else:
        validate_seed_registry(registry)
    cohorts = registry["cohorts"]
    cohort = cohorts.get(cohort_id)
    if not isinstance(cohort, dict):
        raise KeyError(f"Unknown seed cohort '{cohort_id}'.")
    return deepcopy(cohort)


def get_model_roster(
    roster_id: str,
    registry: dict[str, Any] | None = None,
    *,
    include_disabled: bool = False,
) -> dict[str, Any]:
    if registry is None:
        registry = load_model_roster_registry()
    else:
        validate_model_roster_registry(registry)
    rosters = registry["rosters"]
    actors_by_id = registry["actors"]
    roster = rosters.get(roster_id)
    if not isinstance(roster, dict):
        raise KeyError(f"Unknown model roster '{roster_id}'.")
    actors = [deepcopy(actors_by_id[actor_id]) for actor_id in roster["actor_ids"]]
    disabled = [actor["actor_id"] for actor in actors if not actor["enabled"]]
    if disabled and not include_disabled:
        raise ValueError(
            f"Roster '{roster_id}' includes disabled actors: {', '.join(disabled)}. "
            "Enable them after confirming OpenRouter availability/pricing, or pass include_disabled=True for inspection."
        )
    return {
        "schema_version": "v1",
        "roster_id": roster_id,
        "roster": deepcopy(roster),
        "actors": actors,
        "prompt_pipeline": deepcopy(registry.get("prompt_pipeline")),
    }


def _validate_schema(payload: dict[str, Any], schema_ref: str) -> None:
    validator = schema_validator(schema_ref)
    try:
        validator.validate(payload)
    except ValidationError as error:
        path = "/" + "/".join(str(part) for part in error.absolute_path)
        raise ValueError(f"{schema_ref} validation failed at {path}: {error.message}") from error


def _read_json(path: Path) -> dict[str, Any]:
    parsed = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError(f"{path} must contain a JSON object.")
    return parsed
