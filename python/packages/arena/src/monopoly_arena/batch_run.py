from __future__ import annotations

import argparse
import asyncio
from contextlib import ExitStack
import importlib
import json
from pathlib import Path
from typing import Any, Callable

from monopoly_telemetry import build_experiment_manifest, build_review_cost_aggregate, build_run_files, usage_calls_jsonl
from monopoly_telemetry.run_files import read_json_object
from monopoly_telemetry.writer_jsonl import atomic_write_text, decode_json, read_jsonl_strict, write_jsonl

from .batch_artifacts import (
    BatchReports,
    BatchRunSpec,
    batch_artifact_manifest,
    batch_paths,
    batch_type_for,
    build_batch_run_specs,
    build_run_entry,
    check_batch_plan,
    nonnegative_amount,
    normalized_batch_config,
    recorded_cost_stop,
    recorded_token_stop,
    should_stop_for_budget,
    token_limit,
    token_usage,
    write_batch_dynamic_artifacts,
    write_batch_static_artifacts,
)
from .llm_runner import LlmRunner
from .openrouter_client import OpenRouterClient, read_openrouter_metadata
from .ownership import claim_output
from .paths import artifact_id, default_players_config_path, resolve_repo_path
from .player_config import build_player_configs, default_provider_for_model, normalize_provider, normalize_reasoning
from .replay_verification import completed_run_exists
from .treatment import treatment_fingerprint


def _resume_settings(config: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    if not paths["batch_config"].exists():
        return config
    saved = read_json_object(paths["batch_config"])
    if saved.get("batch_type") != "full_game" or saved.get("batch_id") != paths["batch_dir"].name:
        raise ValueError("Existing batch configuration is unreadable or belongs to a different batch.")
    if config.get("resume") is False:
        raise FileExistsError(f"Batch already exists: {paths['batch_dir']}")
    # Older launchers saved these limits only alongside the permutation inputs.
    if "max_trade_exchanges" not in saved or "max_auction_actions" not in saved:
        seats = read_json_object(paths["seat_manifest"]).get("assignments")
        if isinstance(seats, list) and seats:
            material = _dict(_dict(seats[0]).get("permutation_seed_material"))
            for key in ("max_trade_exchanges", "max_auction_actions"):
                if key in material:
                    saved.setdefault(key, material[key])
    # Keep the recorded caps on a retry unless the caller explicitly supplies new ones.
    limits = ("max_trade_exchanges", "max_auction_actions", "max_turns", "cost_budget", "token_budget")
    return {**{key: saved[key] for key in limits if key in saved}, **config}


async def run_batch(
    config: dict[str, Any],
    *,
    runs_dir: Path | None = None,
    openrouter_factory: Callable[[], Any] | None = None,
) -> Path:
    batch_id = artifact_id(config.get("batch_id", config.get("output_dir", "batch")))
    root = str(runs_dir) if runs_dir is not None else config.get("run_artifact_root", "runs")
    if not isinstance(root, str) or not root.strip():
        raise ValueError("run_artifact_root must name a runs directory.")
    runs_root = resolve_repo_path(root)
    batch_type = batch_type_for(config)
    batches = runs_root / "batches"
    if batch_type == "full_game":
        with claim_output(batches / batch_id):
            return await _run_full_batch(config, batch_id, runs_root, openrouter_factory)

    # Screen the complete selection before reserving names or spending on either component.
    normalized_batch_config(config, batch_id=batch_id, runs_root=runs_root)
    catalog = importlib.import_module("monopoly_microbench.catalog")
    snapshot = catalog.ScenarioCatalog()
    suite_id = str(config.get("micro_suite_id") or config.get("suite_id") or "micro-v1")
    suite = snapshot.suite(suite_id)
    if config.get("prompt_condition", "live_game") not in suite["prompt_conditions"]:
        raise ValueError("Unsupported prompt_condition for this micro suite.")
    selected = config.get("scenario_ids")
    if selected is None:
        selected = suite["scenario_ids"]
    if not isinstance(selected, list) or not selected or not all(isinstance(value, str) for value in selected):
        raise ValueError("Select at least one scenario ID.")
    sources = catalog.preflight_selection(selected, catalog=snapshot)
    model_configs = _micro_models(config)
    model_ids = [_safe_micro_id(row["openrouter_model_id"]) for row in model_configs]
    if len({name.casefold() for name in model_ids}) != len(model_ids):
        raise ValueError("Model IDs would share the same micro run directory.")

    mixed = batch_type == "mixed"
    micro_id = artifact_id(config.get("micro_batch_id", f"{batch_id}-micro-suite")) if mixed else batch_id
    names = [batch_id]
    if mixed:
        full_id = artifact_id(config.get("full_game_batch_id", f"{batch_id}-full-game"))
        names.extend((micro_id, full_id))
        if len({name.casefold() for name in names}) != 3:
            raise ValueError("Mixed batch components require distinct batch IDs.")
    with ExitStack() as owners:
        for name in sorted(names, key=str.casefold):
            owners.enter_context(claim_output(batches / name))
        # A micro run has no resume protocol. Check collisions before full games can spend.
        for name in dict.fromkeys((batch_id, micro_id)):
            directory = batches / name
            if directory.exists() and any(directory.iterdir()):
                raise FileExistsError(f"Batch directory already in use: {directory}")
        for model in model_ids:
            for scenario in sources:
                target = runs_root / "micro" / artifact_id(f"{micro_id}-{model}-{scenario}")
                if target.exists():
                    raise FileExistsError(f"Micro run already exists: {target}")
        components = []
        full_budget = None
        if mixed and config.get("seeds"):
            full_config = {**config, "batch_type": "full_game", "batch_id": full_id}
            full_index = await _run_full_batch(full_config, full_id, runs_root, openrouter_factory)
            full_budget = json.loads((full_index.parent / "budget_report.json").read_bytes())
            components.append({"component_type": "full_game", "run_index_jsonl": str(full_index)})
        micro_index = await _run_micro_suite_batch(
            config, batch_id=micro_id, suite_id=suite_id, sources=sources, full_budget=full_budget,
            runs_root=runs_root, model_configs=model_configs, openrouter_factory=openrouter_factory,
        )
        if not mixed:
            return micro_index
        components.append({"component_type": "micro_suite", "run_index_jsonl": str(micro_index)})
        return _write_mixed_index(batches / batch_id, components)


async def _run_full_batch(
    config: dict[str, Any], batch_id: str, runs_root: Path, openrouter_factory: Callable[[], Any] | None,
) -> Path:
    paths = batch_paths(runs_root, batch_id)
    config = _resume_settings(config, paths)
    normalized_config = normalized_batch_config(config, batch_id=batch_id, runs_root=runs_root)
    players_path = config.get("players")
    max_turns = normalized_config["max_turns"]
    max_trade_exchanges = normalized_config["max_trade_exchanges"]
    max_auction_actions = normalized_config["max_auction_actions"]
    players_file = (
        resolve_repo_path(str(players_path))
        if players_path
        else default_players_config_path()
    )

    normalized_config["players"] = str(players_file)
    players = build_player_configs(requested_players=None, config_path=players_file)
    factory = openrouter_factory or OpenRouterClient
    specs = build_batch_run_specs(
        batch_id=batch_id,
        seeds=normalized_config["seeds"],
        matches=normalized_config["matches"],
        players=players,
        seat_mode=normalized_config["seat_permutation"],
        batch_seed=normalized_config["batch_seed"],
        max_turns=max_turns,
        max_trade_exchanges=max_trade_exchanges,
        max_auction_actions=max_auction_actions,
    )
    check_batch_plan(paths, normalized_config, specs)
    run_entries = _existing_runs(paths["run_index"], runs_root, specs, resume=normalized_config["resume"])
    if not normalized_config["continue_on_failure"] and any(row["status"] == "failed" for row in run_entries):
        raise ValueError("A previous game failed. Check its evidence before continuing the batch.")
    seen_run_ids = {entry["run_id"] for entry in run_entries}
    budget_stop_reason = should_stop_for_budget(normalized_config, run_entries)
    prior_budget = read_json_object(paths["budget_report"]) if run_entries else {}
    if run_entries:
        # A later provider quote cannot stand in for the original launch price.
        pricing_snapshot = read_json_object(paths["model_pricing_snapshot"])
        credits_before = _dict(prior_budget.get("credits_before"))
    else:
        pricing_snapshot, credits_before = await read_openrouter_metadata(factory)
    write_batch_static_artifacts(
        paths=paths,
        config=normalized_config,
        players=players,
        specs=specs,
        pricing_snapshot=pricing_snapshot,
        credits_before=credits_before,
    )

    reports = BatchReports()

    def publish(credits_after: dict[str, Any]) -> None:
        write_batch_dynamic_artifacts(
            reports=reports,
            paths=paths, config=normalized_config, run_entries=run_entries,
            credits_before=credits_before, credits_after=credits_after, budget_stop_reason=budget_stop_reason,
        )

    for spec in specs:
        if budget_stop_reason:
            break
        if spec.run_id in seen_run_ids:
            continue
        run_files = build_run_files(runs_root, spec.run_id)
        with claim_output(run_files.run_dir, new_run=True):
            runner = LlmRunner(
                seed=spec.seed,
                players=spec.players,
                run_id=spec.run_id,
                openrouter=factory(),
                run_files=run_files,
                max_turns=max_turns,
                event_delay_s=0,
                max_trade_exchanges=max_trade_exchanges,
                max_auction_actions=max_auction_actions,
                seat_assignment_metadata=spec.seat_metadata,
            )

            run_files.write_snapshot(runner.get_snapshot())

            try:
                await runner.run()
                entry = build_run_entry(spec=spec, run_dir=run_files.run_dir, status="completed")
            except Exception as exc:
                entry = build_run_entry(spec=spec, run_dir=run_files.run_dir, status="failed", error=str(exc))
                if not normalized_config["continue_on_failure"]:
                    run_entries.append(entry)
                    budget_stop_reason = should_stop_for_budget(normalized_config, run_entries)
                    publish({})
                    raise
        run_entries.append(entry)
        budget_stop_reason = should_stop_for_budget(normalized_config, run_entries)
        publish({})

    if len(run_entries) > len(seen_run_ids):
        _, credits_after = await read_openrouter_metadata(factory, include_models=False)
    else:
        credits_after = _dict(prior_budget.get("credits_after"))
    publish(credits_after)

    return paths["run_index_jsonl"]


def _write_mixed_index(parent_dir: Path, component_entries: list[dict[str, str]]) -> Path:
    parent_index = parent_dir / "run_index.jsonl"
    write_jsonl(parent_index, component_entries)
    _write_json(
        parent_dir / "batch_config.json",
        {
            "schema_version": "v1",
            "batch_protocol_version": "batch_protocol_v1",
            "batch_id": parent_dir.name,
            "batch_type": "mixed",
            "components": component_entries,
            "prompt_pipeline": {
                "status": "unchanged",
                "note": "Mixed batch orchestration does not change prompt construction, content, tools, or retry behavior.",
            },
        },
    )
    return parent_index


async def _run_micro_suite_batch(
    config: dict[str, Any],
    *,
    full_budget: dict[str, Any] | None = None,
    batch_id: str,
    suite_id: str,
    sources: dict[str, bytes],
    runs_root: Path,
    model_configs: list[dict[str, Any]],
    openrouter_factory: Callable[[], Any] | None,
) -> Path:
    paths = batch_paths(runs_root, batch_id)
    batch_dir = paths["batch_dir"]
    batch_dir.mkdir(parents=True, exist_ok=True)
    prompt_condition = str(config.get("prompt_condition") or "live_game")
    model_ids = [str(row["openrouter_model_id"]) for row in model_configs]

    micro_runner = importlib.import_module("monopoly_microbench.runner")
    selected_scenarios = list(sources)
    normalized_config = {
        **normalized_batch_config(
            {
                **config,
                "batch_type": "micro_suite",
                "matches": len(model_ids) * len(selected_scenarios),
                "seeds": [],
                "players": config.get("players"),
            },
            batch_id=batch_id,
            runs_root=runs_root,
        ),
        "micro_suite_id": suite_id,
        "scenario_ids": selected_scenarios,
        "model_ids": model_ids,
        "models": model_configs,
        "prompt_condition": prompt_condition,
    }
    _write_json(paths["batch_config"], normalized_config)
    _write_json(paths["model_config"], {"schema_version": "v1", "models": model_configs})
    _write_json(
        paths["experiment_manifest"],
        build_experiment_manifest(
            experiment_id=batch_id,
            benchmark_tracks=["micro_suite"],
            models=model_configs,
            reasoning_policy=None,
            batch_type="micro_suite",
            run_count=len(model_configs) * len(selected_scenarios),
        ),
    )

    factory = openrouter_factory or OpenRouterClient
    pricing_snapshot, credits_before = await read_openrouter_metadata(factory)
    _write_json(paths["model_pricing_snapshot"], pricing_snapshot)

    result_entries: list[dict[str, Any]] = []
    usage = _MicroUsage()
    budget_stop_reason = usage.stop_reason(normalized_config, full_budget)
    continue_on_failure = bool(config.get("continue_on_failure", False))
    for model_config in model_configs:
        model_id = str(model_config["openrouter_model_id"])
        for scenario_id in selected_scenarios:
            if budget_stop_reason:
                break
            run_id = f"{batch_id}-{_safe_micro_id(model_id)}-{scenario_id}"
            failure = None
            try:
                run = await micro_runner.run_fixture(
                    micro_runner.MicroRunConfig(
                        scenario_id=scenario_id,
                        openrouter_model_id=model_id,
                        prompt_condition=prompt_condition,
                        reasoning=model_config["reasoning"],
                        provider=model_config["provider"],
                        run_id=run_id,
                    ),
                    json.loads(sources[scenario_id]),
                    runs_dir=runs_root,
                    openrouter_factory=factory,
                )
                result = run.result
                status = "completed"
                error = None
            except FileExistsError:
                # A competing launch owns that directory and any charges inside it.
                raise
            except Exception as exc:
                failure = exc
                result = {}
                status = "failed"
                error = str(exc)
            entry = {
                "schema_version": "v1",
                "batch_protocol_version": "batch_protocol_v1",
                "batch_type": "micro_suite",
                "batch_id": batch_id,
                "run_index": len(result_entries),
                "run_id": run_id,
                "status": status,
                "error": error,
                "run_dir": str(runs_root / "micro" / run_id),
                "suite_id": suite_id,
                "scenario_id": scenario_id,
                "model_id": model_id,
                "reasoning": model_config["reasoning"],
                "provider": model_config["provider"],
                "prompt_condition": prompt_condition,
                "result": result,
            }
            result_entries.append(entry)
            usage.record(entry)
            budget_stop_reason = usage.stop_reason(normalized_config, full_budget)
            _write_micro_batch_dynamic(paths, normalized_config, result_entries, usage, credits_before, {}, budget_stop_reason)
            if failure is not None and not continue_on_failure:
                raise failure
        if budget_stop_reason:
            break
    _, credits_after = await read_openrouter_metadata(factory, include_models=False)
    _write_micro_batch_dynamic(paths, normalized_config, result_entries, usage, credits_before, credits_after, budget_stop_reason)
    return paths["run_index_jsonl"]


def _existing_runs(
    index: Path, runs_root: Path, specs: list[BatchRunSpec], *, resume: bool,
) -> list[dict[str, Any]]:
    """Rebuild accounting from run evidence before admitting any more paid work."""
    prior: dict[str, dict[str, Any]] = {}
    lines = index.with_suffix(".jsonl")
    if index.exists() or lines.exists():
        if not resume:
            raise FileExistsError(f"Batch index already exists: {index}")
        if index.exists():
            payload = json.loads(index.read_bytes())
            rows = payload.get("runs") if isinstance(payload, dict) else None
        else:
            rows = read_jsonl_strict(lines)
        if not isinstance(rows, list):
            raise ValueError(f"Invalid batch index: {index}")
        for row in rows:
            run_id = row.get("run_id") if isinstance(row, dict) else None
            if not isinstance(run_id, str) or run_id in prior or row.get("status") not in {"completed", "failed"}:
                raise ValueError(f"Invalid batch entry: {index}")
            prior[run_id] = row
    entries = []
    for spec in specs:
        run_dir = runs_root / spec.run_id
        previous = prior.pop(spec.run_id, None)
        if previous is None and not run_dir.exists():
            continue
        if not resume:
            raise FileExistsError(f"Run already exists: {run_dir}")
        config = read_json_object(run_dir / "run_config.json")
        if (config.get("run_id") != spec.run_id or config.get("seed") != spec.seed
                or config.get("players") != [player.to_record() for player in spec.players]):
            raise ValueError(f"Run configuration missing or changed: {run_dir}")
        if config.get("treatment_fingerprint") != treatment_fingerprint():
            raise ValueError(f"Cannot resume a batch under a different executable treatment: {run_dir}")
        if completed_run_exists(run_dir):
            entries.append(build_run_entry(spec=spec, run_dir=run_dir, status="completed"))
        elif previous and previous["status"] == "failed" and (run_dir / "failure.json").is_file():
            entries.append(build_run_entry(spec=spec, run_dir=run_dir, status="failed", error=previous.get("error")))
        else:
            raise ValueError(f"Run evidence is incomplete or inconsistent: {run_dir}")
    if prior:
        raise ValueError("Existing batch contains runs outside the requested plan.")
    return entries


def _micro_models(config: dict[str, Any]) -> list[dict[str, Any]]:
    # Published configs have both the short ID list and the detailed models.
    # Reusing one must preserve the routing and reasoning used on the wire.
    values = config.get("models", config.get("model_ids"))
    default_reasoning = normalize_reasoning(config.get("reasoning"))
    default_provider = normalize_provider(config.get("provider"))
    if "models" not in config and "model_ids" not in config:
        players_path = config.get("players")
        players_file = resolve_repo_path(str(players_path)) if players_path else default_players_config_path()
        return [
            {
                "openrouter_model_id": player.openrouter_model_id,
                "model_display_name": player.model_display_name,
                "reasoning": default_reasoning if "reasoning" in config else player.reasoning,
                "provider": default_provider or player.provider,
            }
            for player in build_player_configs(requested_players=None, config_path=players_file)
        ]
    if not isinstance(values, list) or not values:
        raise ValueError("Micro-suite batch requires at least one model id.")
    models = []
    for value in values:
        entry = _dict(value)
        aliases = [entry[key] for key in ("openrouter_model_id", "model_id", "id") if key in entry]
        model_id = aliases[0] if aliases else value
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError("Invalid micro-suite model id.")
        if any(alias != model_id for alias in aliases):
            raise ValueError("Conflicting micro-suite model ids.")
        model = {
            "openrouter_model_id": model_id,
            "reasoning": normalize_reasoning(entry.get("reasoning", default_reasoning)),
            "provider": normalize_provider(entry.get("provider", default_provider)) or default_provider_for_model(model_id),
        }
        if entry:
            model["model_display_name"] = entry.get("model_display_name") or entry.get("display_name")
        models.append(model)
    if "models" in config and "model_ids" in config and config["model_ids"] != [m["openrouter_model_id"] for m in models]:
        raise ValueError("Micro-suite model_ids do not match the configured models.")
    return models


class _MicroUsage:
    """Account once when a scenario finishes. Round only the published totals."""

    def __init__(self) -> None:
        self.totals = _empty_usage_totals()
        self.by_model: dict[str, dict[str, Any]] = {}
        self.by_run: dict[str, dict[str, Any]] = {}

    def record(self, entry: dict[str, Any]) -> None:
        totals = _run_usage_totals(entry)
        _add_usage_totals(self.totals, totals)
        for groups, key in ((self.by_model, "model_id"), (self.by_run, "run_id")):
            row = groups.setdefault(entry[key], _empty_usage_totals())
            row["run_count"] = row.get("run_count", 0) + 1
            _add_usage_totals(row, totals)

    def stop_reason(self, config: dict[str, Any], full_budget: dict[str, Any] | None) -> str | None:
        if config["budget_policy"] != "stop_immediately":
            return None
        # In a mixed batch the full games have already consumed part of both caps.
        known = self.totals["known_cost_subtotal"]
        tokens = self.totals["known_token_subtotal"]
        tokens_complete = self.totals["total_tokens"] is not None
        complete = self.totals["cost"] is not None
        if full_budget is not None:
            known += full_budget["known_cost_subtotal"]
            tokens += full_budget["known_token_subtotal"]
            tokens_complete = tokens_complete and full_budget["token_coverage"] == "complete"
            complete = complete and full_budget["cost_coverage"] == "complete"
        reason = recorded_cost_stop(config["cost_budget"], round(known, 10), complete=complete)
        if reason:
            return reason
        return recorded_token_stop(token_limit(config), tokens, complete=tokens_complete)


def _write_micro_batch_dynamic(
    paths: dict[str, Path],
    config: dict[str, Any],
    entries: list[dict[str, Any]],
    usage: _MicroUsage,
    credits_before: dict[str, Any],
    credits_after: dict[str, Any],
    budget_stop_reason: str | None,
) -> None:
    _write_json(paths["run_index"], {"schema_version": "v1", "runs": entries})
    write_jsonl(paths["run_index_jsonl"], entries)
    write_jsonl(paths["results"], entries)
    leaderboard = _micro_leaderboard(entries)
    _write_json(paths["leaderboard"], leaderboard)
    _write_json(paths["category_breakdown"], _micro_category_breakdown(entries))
    _write_json(paths["scorecard_summary"], {"schema_version": "v1", "batch_type": "micro_suite", "leaderboard": leaderboard})
    _write_json(paths["statistical_summary"], _micro_statistical_summary(entries))
    totals = _rounded_usage(usage.totals)
    groups = {
        "by_model": {key: _rounded_usage(row) for key, row in usage.by_model.items()},
        "by_run": {key: _rounded_usage(row) for key, row in usage.by_run.items()},
    }
    source = {"source": "openrouter_actuals_only", "local_tokenizer_estimates_used": False}
    token_fields = {
        "token_coverage": "complete" if totals["total_tokens"] is not None else "partial_or_missing",
        "known_token_subtotal": totals["known_token_subtotal"],
    }
    cost_fields = {
        "cost_coverage": "complete" if totals["cost"] is not None else "partial_or_missing",
        "known_cost_subtotal": totals["known_cost_subtotal"],
    }
    _write_json(paths["usage_summary"], {
        "schema_version": "v1", "usage_accounting_version": "micro_batch_usage_summary_v1", **source,
        "total_tokens": totals["total_tokens"], "total_cost": totals["cost"], **token_fields, **cost_fields,
    })
    _write_json(paths["token_report"], {
        "schema_version": "v1", "usage_accounting_version": "micro_batch_token_report_v1", **source,
        "totals": totals, **groups, **token_fields,
    })
    _write_json(paths["cost_report"], {
        "schema_version": "v1", "usage_accounting_version": "micro_batch_cost_report_v1", **source,
        "total_actual_cost": totals["cost"], **groups, **cost_fields,
    })
    review_cost_aggregate = build_review_cost_aggregate(
        batch_id=str(config.get("batch_id") or "micro_suite"),
        batch_type="micro_suite",
        entries=entries,
    )
    _write_json(paths["review_cost_aggregate"], review_cost_aggregate)
    write_jsonl(paths["review_cost_calls"], usage_calls_jsonl(review_cost_aggregate))
    _write_json(
        paths["budget_report"],
        {
            "schema_version": "v1",
            "budget_report_version": "micro_batch_budget_report_v1",
            "budget_policy": config.get("budget_policy"),
            "token_budget": config.get("token_budget"),
            "actual_tokens": totals["total_tokens"],
            "cost_budget": config.get("cost_budget"),
            "actual_cost": totals["cost"],
            **token_fields,
            **cost_fields,
            "stop_reason": budget_stop_reason,
            "credits_before": credits_before,
            "credits_after": credits_after,
            "source": "openrouter_actuals_only",
            "local_tokenizer_estimates_used": False,
        },
    )
    _write_json(paths["batch_manifest"], _micro_batch_manifest(config, entries, paths))
    _write_json(paths["artifact_manifest"], batch_artifact_manifest(paths))


def _micro_leaderboard(entries: list[dict[str, Any]]) -> dict[str, Any]:
    by_model: dict[str, dict[str, Any]] = {}
    for entry in entries:
        model_id = str(entry.get("model_id") or "unknown")
        row = by_model.setdefault(model_id, {"model_id": model_id, "scenario_count": 0, "completed_count": 0, "scores": []})
        row["scenario_count"] += 1
        if entry.get("status") == "completed":
            row["completed_count"] += 1
        result = _dict(entry.get("result"))
        score = _dict(result.get("score"))
        total = score.get("total")
        if isinstance(total, (int, float)):
            row["scores"].append(float(total))
    rows: list[dict[str, Any]] = []
    for row in by_model.values():
        scores = row.pop("scores")
        row["average_score"] = sum(scores) / len(scores) if scores else None
        row["completion_rate"] = row["completed_count"] / row["scenario_count"] if row["scenario_count"] else 0
        rows.append(row)
    rows.sort(key=lambda row: (row.get("average_score") or 0, row.get("completion_rate") or 0), reverse=True)
    return {
        "schema_version": "v1",
        "leaderboard_version": "micro_suite_leaderboard_v1",
        "rankings": rows,
    }


def _micro_category_breakdown(entries: list[dict[str, Any]]) -> dict[str, Any]:
    by_category: dict[str, dict[str, Any]] = {}
    for entry in entries:
        result = _dict(entry.get("result"))
        category = str(result.get("category") or "unknown")
        score = _dict(result.get("score"))
        total = score.get("total")
        row = by_category.setdefault(category, {"category": category, "count": 0, "scores": []})
        row["count"] += 1
        if isinstance(total, (int, float)):
            row["scores"].append(float(total))
    rows = []
    for row in by_category.values():
        scores = row.pop("scores")
        row["average_score"] = sum(scores) / len(scores) if scores else None
        rows.append(row)
    return {"schema_version": "v1", "category_breakdown_version": "micro_suite_category_breakdown_v1", "categories": rows}


def _micro_statistical_summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    scores: list[float] = []
    for entry in entries:
        result = _dict(entry.get("result"))
        score = _dict(result.get("score"))
        total = score.get("total")
        if isinstance(total, (int, float)):
            scores.append(float(total))
    return {
        "schema_version": "v1",
        "statistical_summary_version": "micro_suite_statistical_summary_v1",
        "scenario_count": len(entries),
        "completed_count": sum(1 for entry in entries if entry.get("status") == "completed"),
        "score": {
            "count": len(scores),
            "mean": sum(scores) / len(scores) if scores else None,
            "min": min(scores) if scores else None,
            "max": max(scores) if scores else None,
        },
    }


def _run_usage_totals(entry: dict[str, Any]) -> dict[str, Any]:
    usage = read_json_object(Path(str(entry.get("run_dir"))) / "usage.json")
    totals = _dict(usage.get("totals"))
    row = _empty_usage_totals()
    for key in row:
        if key in {"cost", "known_cost_subtotal", "total_tokens", "known_token_subtotal"}:
            continue
        value = nonnegative_amount(totals.get(key))
        if value is not None:
            row[key] = int(value)
    tokens, complete = token_usage(usage)
    row["known_token_subtotal"] = tokens
    row["total_tokens"] = tokens if complete else None
    row["cost"] = nonnegative_amount(totals.get("cost"))
    known = nonnegative_amount(usage.get("known_cost_subtotal"))
    if usage.get("cost_coverage", "complete") != "complete":
        row["cost"] = None
    row["known_cost_subtotal"] = row["cost"] if row["cost"] is not None else known or 0.0
    for alias, source in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
        if nonnegative_amount(totals.get(alias)) is None:
            row[alias] = row[source]
    return row


def _empty_usage_totals() -> dict[str, Any]:
    return {
        "prompt_tokens": 0,
        "input_tokens": 0,
        "completion_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "known_token_subtotal": 0,
        "native_prompt_tokens": 0,
        "native_completion_tokens": 0,
        "native_total_tokens": 0,
        "reasoning_tokens": 0,
        "cached_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cost": 0.0,
        "known_cost_subtotal": 0.0,
        "latency_ms": 0,
    }


def _add_usage_totals(target: dict[str, Any], row: dict[str, Any]) -> None:
    for key, value in row.items():
        if key in {"cost", "total_tokens"}:
            # Unknown totals propagate, while known subtotals continue to accumulate.
            target[key] = None if value is None or target[key] is None else target[key] + value
        elif key == "known_cost_subtotal" and isinstance(value, (int, float)):
            target[key] = float(target.get(key) or 0.0) + float(value)
        elif isinstance(value, (int, float)):
            target[key] = int(target.get(key) or 0) + int(value)


def _rounded_usage(totals: dict[str, Any]) -> dict[str, Any]:
    row = totals.copy()
    for key in ("cost", "known_cost_subtotal"):
        if isinstance(row.get(key), (int, float)):
            row[key] = round(float(row[key]), 10)
    return row


def _micro_batch_manifest(config: dict[str, Any], entries: list[dict[str, Any]], paths: dict[str, Path]) -> dict[str, Any]:
    return {
        "schema_version": "v1",
        "batch_manifest_version": "micro_suite_batch_manifest_v1",
        "batch_id": config.get("batch_id"),
        "batch_type": "micro_suite",
        "batch_dir": str(paths["batch_dir"]),
        "run_count": len(entries),
        "runs": [
            {
                "run_index": entry.get("run_index"),
                "run_id": entry.get("run_id"),
                "run_dir": entry.get("run_dir"),
                "status": entry.get("status"),
                "scenario_id": entry.get("scenario_id"),
                "model_id": entry.get("model_id"),
            }
            for entry in entries
        ],
    }


def _safe_micro_id(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in {"-", "_", "."} else "_" for ch in value) or "model"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(payload, indent=2, allow_nan=False))


def _load_config(path: Path) -> dict[str, Any]:
    return decode_json(path.read_bytes())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m monopoly_arena.batch_run")
    parser.add_argument("--config", type=str, required=True)
    parser.add_argument("--runs-dir", type=str, default=None)
    args = parser.parse_args(argv)

    config_path = resolve_repo_path(args.config)
    config = _load_config(config_path)
    runs_dir = resolve_repo_path(args.runs_dir) if args.runs_dir else None
    asyncio.run(run_batch(config, runs_dir=runs_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
