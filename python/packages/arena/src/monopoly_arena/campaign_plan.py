"""Build the local long-horizon v1 matrix without opening a campaign or a gateway."""
from __future__ import annotations

import hashlib
import itertools
import json
import random
import re
from pathlib import Path
from typing import Any

from monopoly_telemetry.writer_jsonl import decode_json

from . import treatment
from .baselines import BASELINE_IDS
from .batch_artifacts import budget_policy
from .paths import artifact_id, resolve_repo_path
from .research_registry import (
    get_model_roster,
    get_seed_cohort,
    validate_campaign_config,
)

LONG_CAMPAIGN_PROTOCOL_VERSION = "long_horizon_campaign_v1"
SUPPORTED_SEAT_MODES = {"configured_order", "full", "latin_square", "seeded_random"}

# These ordered filenames are part of the v1 campaign manifest.
PLAN_FILES = (
    "campaign_config.json", "campaign_manifest.json", "seed_manifest.json", "model_roster.json",
    "baseline_roster.json", "run_matrix.json", "run_matrix.jsonl", "execution_manifest.json",
    "execution_manifest.jsonl", "execution_preflight_snapshot.json",
)
REPORT_FILES = (
    "endpoint_snapshot_before.json", "endpoint_snapshot_after.json", "credits_before.json",
    "credits_after.json", "budget_report.json", "results.jsonl", "results.csv", "run_results.json",
    "leaderboard.json", "leaderboard.csv", "statistics.json", "baseline_comparison.json",
    "paper_report.md", "execution_result.json",
)
INDEX_FILES = ("batch_runner_compatibility.json", "artifact_manifest.json")


def campaign_paths(runs_root: Path, campaign_id: str) -> dict[str, Path]:
    directory = runs_root / "campaigns" / artifact_id(campaign_id)
    paths = {"campaign_dir": directory}
    for name in (*PLAN_FILES, *REPORT_FILES, *INDEX_FILES):
        path = directory / name
        # Secondary representations keep the original format-specific keys.
        label = name.replace(".", "_") if name.endswith(".csv") or name in (
            "run_matrix.jsonl", "execution_manifest.jsonl"
        ) else path.stem
        paths[label] = path
    return paths


def load_campaign_config(path: Path | str) -> dict[str, Any]:
    parsed = decode_json(resolve_repo_path(str(path)).read_bytes())
    if not isinstance(parsed, dict):
        raise ValueError(f"{path} must contain a JSON object.")
    validate_campaign_config(parsed)
    return parsed


def build_campaign_plan(
    config: dict[str, Any],
    *,
    seed_registry: dict[str, Any] | None = None,
    roster_registry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    validate_campaign_config(config)
    if config["campaign_config_version"] != "long_horizon_campaign_config_v1":
        raise ValueError("The local long_campaign runner requires a v1 configuration. Use the cloud runner for v2.")
    normalized = _normalized_campaign_config(config)
    seed_cohort = get_seed_cohort(str(config["seed_cohort"]), seed_registry)
    roster_bundle = get_model_roster(
        str(config["model_roster"]),
        roster_registry,
        include_disabled=config.get("allow_disabled_actors") is True,
    )
    actors = [
        {**actor, "roster_slot_index": index, "roster_actor_ref": f"{actor['actor_id']}#{index}"}
        for index, actor in enumerate(roster_bundle["actors"])
    ]
    rows = _build_run_matrix(config=config, seed_cohort=seed_cohort, actors=actors)
    execution_manifest = _assign_execution_order(config, rows)
    return {
        "schema_version": "v1",
        "campaign_protocol_version": LONG_CAMPAIGN_PROTOCOL_VERSION,
        "campaign_config": normalized,
        "seed_manifest": _seed_manifest(config, seed_cohort),
        "model_roster": _model_roster_manifest(config, roster_bundle, actors),
        "baseline_roster": _baseline_roster_manifest(config, actors),
        "run_matrix": rows,
        "execution_manifest": execution_manifest,
        "batch_runner_compatibility": _batch_runner_compatibility(config, rows),
        "campaign_manifest": _campaign_manifest(config, seed_cohort, actors, rows),
    }


def _build_run_matrix(
    *,
    config: dict[str, Any],
    seed_cohort: dict[str, Any],
    actors: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    # Seed and seat permutations do not change roster eligibility or game limits.
    common = {
        "schema_version": "v1",
        "campaign_protocol_version": LONG_CAMPAIGN_PROTOCOL_VERSION,
        "campaign_id": config["campaign_id"],
        "benchmark_id": config["benchmark_id"],
        "seed_cohort": seed_cohort["cohort_id"],
        "seat_permutation": config["seat_permutation"],
        "max_turns": int(config["max_turns"]),
        **_cell_treatment_config(config),
        "contains_baseline": any(actor["actor_type"] == "baseline" for actor in actors),
        "runnable_with_current_batch_runner": all(_enabled_llm(actor) for actor in actors),
        "runnable_with_long_runner": all(
            _enabled_llm(actor)
            or (actor["actor_type"] == "baseline" and actor.get("baseline_id") in BASELINE_IDS)
            for actor in actors
        ),
        "status": "planned",
    }
    rows: list[dict[str, Any]] = []
    repetitions = range(int(config["repetitions_per_seed"]))
    for seed_entry, repetition_index in itertools.product(seed_cohort["seeds"], repetitions):
        seed = int(seed_entry["seed"])
        for permutation_id, ordered, material in _seat_orders(config, actors, seed, repetition_index):
            seated = [_seat_actor(actor, i) for i, actor in enumerate(ordered)]
            run_index = len(rows)
            run_id, resume_key = _cell_identity(
                config, seed=seed, repetition_index=repetition_index,
                permutation_id=permutation_id, actors=seated, run_index=run_index,
            )
            rows.append({
                **common,
                "run_index": run_index,
                "run_id": run_id,
                "seed": seed,
                "seed_label": seed_entry.get("label"),
                "seed_rationale": seed_entry.get("rationale"),
                "repetition_index": repetition_index,
                "permutation_id": permutation_id,
                "permutation_seed_material": material,
                "actors": seated,
                "baseline_strategies": _baseline_strategies(seated),
                "resume_key": resume_key,
                "prompt_pipeline": prompt_marker(
                    "This planned cell only assigns seed, seat, and actor ids; it does not change prompts."
                ),
            })
    return rows


def _assign_execution_order(
    config: dict[str, Any],
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Annotate the new matrix in place, retaining its original order for resume checks."""
    seed = config.get("execution_order_seed")
    randomized = type(seed) is int

    def order_key(row: dict[str, Any]) -> str:
        if not randomized:
            return f"natural:{row['run_index']:012d}"
        return _sha256_hex({
            "campaign_id": config["campaign_id"],
            "execution_order_seed": seed,
            "run_id": row["run_id"],
            "run_index": row["run_index"],
        })

    ordered_runs = []
    # The input is in run-index order. Stable sorting preserves that tie-break.
    for row in rows:
        row["execution_order_key"] = order_key(row)
    ranked = sorted(rows, key=lambda row: row["execution_order_key"])
    for rank, row in enumerate(ranked):
        row["execution_rank"] = rank
        row["execution_order_seed"] = seed if randomized else None
        ordered_runs.append({key: row[key] for key in (
            "execution_rank", "run_index", "run_id", "seed", "repetition_index",
            "permutation_id", "execution_order_key",
        )})
    return {
        "schema_version": "v1",
        "execution_manifest_version": "long_horizon_execution_manifest_v1",
        "campaign_id": config["campaign_id"],
        "strategy": "sha256_key_sort" if randomized else "natural_run_index",
        "execution_order_seed": seed if randomized else None,
        "sequential_execution": True,
        "concurrency_requested": int(config.get("concurrency") or 1),
        "concurrency_effective": 1,
        "temporal_drift_control": (
            "Randomized sequential order interleaves seeds and seats across the campaign."
            if randomized
            else "Natural order only; use execution_order_seed for confirmatory or calibration campaigns."
        ),
        "ordered_runs": ordered_runs,
        "prompt_pipeline": prompt_marker(
            "Execution ordering schedules fixed campaign cells only and is never included in model-facing content."
        ),
    }


def _seat_orders(
    config: dict[str, Any],
    actors: list[dict[str, Any]],
    seed: int,
    repetition_index: int,
) -> list[tuple[str, list[dict[str, Any]], dict[str, Any]]]:
    mode = config["seat_permutation"]
    seed_material = {
        "campaign_id": config["campaign_id"],
        "seed": seed,
        "repetition_index": repetition_index,
        "mode": mode,
        "max_turns": int(config["max_turns"]),
        "roster_slots": [actor["roster_actor_ref"] for actor in actors],
    }
    if mode == "configured_order":
        return [("configured_order:0", list(actors), seed_material)]
    if mode == "latin_square":
        return [
            (
                f"latin_square:{offset}",
                actors[offset:] + actors[:offset],
                seed_material,
            )
            for offset in range(len(actors))
        ]
    if mode == "full":
        return [
            (f"full:{index}", list(order), seed_material)
            for index, order in enumerate(itertools.permutations(actors))
        ]
    if mode == "seeded_random":
        selected = list(actors)
        random.Random(deterministic_int(seed_material)).shuffle(selected)
        return [("seeded_random:0", selected, seed_material)]
    raise ValueError(f"Unsupported seat_permutation mode: {mode}")


def _seat_actor(actor: dict[str, Any], seat_index: int) -> dict[str, Any]:
    row = {
        "seat_index": seat_index,
        "player_id": f"p{seat_index + 1}",
        "actor_id": actor["actor_id"],
        "actor_type": actor["actor_type"],
        "display_name": actor["display_name"],
        "enabled": bool(actor["enabled"]),
        "cost_budget_group": actor["cost_budget_group"],
        "roster_slot_index": actor["roster_slot_index"],
        "roster_actor_ref": actor["roster_actor_ref"],
    }
    for key in (
        "openrouter_model_id",
        "reasoning",
        "provider",
        "billing_policy",
        "top_p",
        "baseline_id",
        "notes",
    ):
        if key in actor:
            row[key] = actor[key]
    return row


def _normalized_campaign_config(config: dict[str, Any]) -> dict[str, Any]:
    return {
        **config,
        "concurrency": int(config.get("concurrency") or 1),
        "execution_order_seed": config.get("execution_order_seed"),
        "budget_policy": budget_policy(config),
        "resume": bool(config.get("resume", True)),
        "continue_on_failure": bool(config.get("continue_on_failure", False)),
        "replay_after_run": bool(config.get("replay_after_run", True)),
        "build_scorecard_after_run": bool(
            config.get("build_scorecard_after_run", True)
        ),
        "build_trace_after_run": bool(config.get("build_trace_after_run", True)),
        "build_failure_taxonomy_after_run": bool(
            config.get("build_failure_taxonomy_after_run", True)
        ),
        "prompt_pipeline": prompt_marker(
            "Campaign configuration changes only run planning and artifact generation, not model-facing prompts."
        ),
    }


def _seed_manifest(
    config: dict[str, Any], seed_cohort: dict[str, Any]
) -> dict[str, Any]:
    return {
        "schema_version": "v1",
        "seed_manifest_version": "long_horizon_seed_manifest_v1",
        "campaign_id": config["campaign_id"],
        "benchmark_id": config["benchmark_id"],
        "seed_cohort": seed_cohort["cohort_id"],
        "cohort_version": seed_cohort["version"],
        "description": seed_cohort["description"],
        "intended_use": seed_cohort["intended_use"],
        "source_cohorts": seed_cohort.get("source_cohorts", []),
        "seeds": seed_cohort["seeds"],
        "prompt_pipeline": prompt_marker(
            "Seed manifests are post-hoc/config artifacts and are never injected into prompts."
        ),
    }


def _model_roster_manifest(
    config: dict[str, Any],
    roster_bundle: dict[str, Any],
    actors: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "schema_version": "v1",
        "model_roster_manifest_version": "long_horizon_model_roster_manifest_v1",
        "campaign_id": config["campaign_id"],
        "benchmark_id": config["benchmark_id"],
        "roster_id": roster_bundle["roster_id"],
        "roster": roster_bundle["roster"],
        "actors": actors,
        "llm_actors": [actor for actor in actors if actor["actor_type"] == "llm"],
        "prompt_pipeline": prompt_marker(
            "Roster metadata selects actors and is not included in model-facing prompt content."
        ),
    }


def _baseline_roster_manifest(
    config: dict[str, Any], actors: list[dict[str, Any]]
) -> dict[str, Any]:
    baselines = [actor for actor in actors if actor["actor_type"] == "baseline"]
    return {
        "schema_version": "v1",
        "baseline_roster_manifest_version": "long_horizon_baseline_roster_manifest_v1",
        "campaign_id": config["campaign_id"],
        "benchmark_id": config["benchmark_id"],
        "baseline_count": len(baselines),
        "baselines": baselines,
        "execution_status": "long_runner_available"
        if baselines
        else "no_baselines_in_selected_roster",
        "prompt_pipeline": prompt_marker(
            "Baselines are non-LLM comparators and must not receive or alter LLM prompts."
        ),
    }


def _campaign_manifest(
    config: dict[str, Any],
    seed_cohort: dict[str, Any],
    actors: list[dict[str, Any]],
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    baseline_count = sum(1 for actor in actors if actor["actor_type"] == "baseline")
    return {
        "schema_version": "v1",
        "campaign_manifest_version": "long_horizon_campaign_manifest_v1",
        "campaign_protocol_version": LONG_CAMPAIGN_PROTOCOL_VERSION,
        "campaign_id": config["campaign_id"],
        "benchmark_id": config["benchmark_id"],
        "dry_run": bool(config["dry_run"]),
        "planning_only": True,
        "execution_status": "planned_not_executed",
        "seed_cohort": seed_cohort["cohort_id"],
        "seed_count": len(seed_cohort["seeds"]),
        "repetitions_per_seed": int(config["repetitions_per_seed"]),
        "seat_permutation": config["seat_permutation"],
        "actor_count": len(actors),
        "baseline_actor_count": baseline_count,
        "llm_actor_count": len(actors) - baseline_count,
        "run_count": len(rows),
        "runnable_with_current_batch_runner_count": sum(
            1 for row in rows if bool(row.get("runnable_with_current_batch_runner"))
        ),
        "runnable_with_long_runner_count": sum(
            1 for row in rows if bool(row.get("runnable_with_long_runner"))
        ),
        "cost_budget": config.get("cost_budget"),
        "minimum_available_credits": config.get("minimum_available_credits"),
        "execution_preflight_path": config.get("execution_preflight_path"),
        "maximum_preflight_age_hours": config.get("maximum_preflight_age_hours"),
        "require_preflight_authorization": bool(
            config.get("require_preflight_authorization", False)
        ),
        "budget_policy": config.get("budget_policy"),
        "concurrency_requested": int(config.get("concurrency") or 1),
        "concurrency_effective": 1,
        "execution_order_seed": config.get("execution_order_seed"),
        "sampling_policy": {
            "temperature": "provider_default_not_sent",
            "top_p": "provider_default_not_sent",
            "reasoning": "actor_specific_reasoning_effort_when_supported",
            "note": (
                "MonopolyBench preserves ecological model stochasticity. The campaign freezes and records "
                "what it sends; it does not claim that unexposed provider internals are deterministic."
            ),
        },
        "resume": config.get("resume"),
        "artifacts": [*PLAN_FILES, *INDEX_FILES],
        "prompt_pipeline": prompt_marker(
            "Campaign planning writes research artifacts only; no prompt builders are touched."
        ),
    }


def _batch_runner_compatibility(
    config: dict[str, Any], rows: list[dict[str, Any]]
) -> dict[str, Any]:
    compatible_count = sum(row["runnable_with_current_batch_runner"] for row in rows)
    reasons: list[str] = []
    if compatible_count != len(rows):
        reasons.append(
            "Selected matrix contains deterministic baseline actors that require long_campaign execution."
        )
    if (
        config["seat_permutation"] in {"latin_square", "full"}
        and len({row["seed"] for row in rows}) > 1
    ):
        reasons.append(
            "Existing batch_run cycles seeds and seats by run index; this campaign matrix explicitly expands every seed-seat cell."
        )
    return {
        "schema_version": "v1",
        "campaign_id": config["campaign_id"],
        "compatible": not reasons,
        "compatible_row_count": compatible_count,
        "total_row_count": len(rows),
        "reasons": reasons,
        "next_step": (
            "Use long_campaign run execution once implemented."
            if reasons
            else "Rows contain only enabled LLM actors; execution adapter can map rows to PlayerConfig."
        ),
        "prompt_pipeline": prompt_marker(
            "Compatibility analysis is post-hoc and does not affect model-facing content."
        ),
    }


def _enabled_llm(actor: dict[str, Any]) -> bool:
    return actor["actor_type"] == "llm" and bool(actor["enabled"])


def _baseline_strategies(actors: list[dict[str, Any]]) -> dict[str, str]:
    return {
        str(actor["player_id"]): str(actor["baseline_id"])
        for actor in actors
        if actor["actor_type"] == "baseline" and actor.get("baseline_id")
    }


def _cell_treatment_config(config: dict[str, Any]) -> dict[str, Any]:
    return {
        "max_trade_exchanges": int(config.get("max_trade_exchanges") or 20),
        "max_auction_actions": int(config.get("max_auction_actions") or 200),
    }


def _actor_treatment(actor: dict[str, Any]) -> dict[str, Any]:
    # Resolve model behavior at the cell, independently of budget/roster metadata.
    return {key: actor.get(key) for key in (
        "seat_index", "player_id", "actor_id", "roster_slot_index", "actor_type",
        "openrouter_model_id", "reasoning", "provider", "baseline_id", "system_prompt", "display_name",
    )}


def _cell_identity(
    config: dict[str, Any],
    *,
    seed: int,
    repetition_index: int,
    permutation_id: str,
    actors: list[dict[str, Any]],
    run_index: int,
) -> tuple[str, str]:
    """Only the resume key adds the benchmark ID. Operational controls affect neither digest."""
    inputs = {
        "campaign_id": config["campaign_id"],
        "treatment_config": _cell_treatment_config(config),
        "treatment_version": "audit_corrected_v2",
        "treatment_fingerprint": treatment.treatment_fingerprint(),
        "seed": seed,
        "repetition_index": repetition_index,
        "permutation_id": permutation_id,
        "max_turns": int(config["max_turns"]),
        "actors": [_actor_treatment(actor) for actor in actors],
    }
    digest = _sha256_hex(inputs)[:10]
    # The v1 resume digest uses the original JSON representation of max_turns.
    resume_key = _sha256_hex({
        **inputs, "benchmark_id": config["benchmark_id"], "max_turns": config["max_turns"],
    })[:16]
    run_id = f"{_safe_id(config['campaign_id'])}-{run_index:04d}-{seed}-{digest}"
    return run_id, resume_key


def prompt_marker(note: str) -> dict[str, str]:
    return {
        "status": "unchanged",
        "note": note,
    }


def deterministic_int(payload: dict[str, Any]) -> int:
    return int(_sha256_hex(payload)[:16], 16)


def _sha256_hex(payload: dict[str, Any]) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _safe_id(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip())
    return safe.strip(".-") or "campaign"
