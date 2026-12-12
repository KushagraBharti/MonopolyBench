from __future__ import annotations

import argparse
import asyncio
import importlib
import json
from pathlib import Path
from typing import Any, Callable

from monopoly_telemetry import build_experiment_manifest, build_review_cost_aggregate, init_run_files, usage_calls_jsonl
from monopoly_telemetry.run_files import read_json_object
from monopoly_telemetry.writer_jsonl import read_jsonl_strict, write_jsonl

from .batch_artifacts import (
    DEFAULT_SEAT_MODE,
    BatchRunSpec,
    batch_paths,
    build_batch_run_specs,
    build_run_entry,
    nonnegative_amount,
    normalized_batch_config,
    recorded_cost_stop,
    should_stop_for_budget,
    write_batch_dynamic_artifacts,
    write_batch_static_artifacts,
)
from .llm_runner import LlmRunner
from .openrouter_client import OpenRouterClient
from .paths import default_players_config_path, resolve_repo_path, resolve_repo_root
from .player_config import build_player_configs
from .replay_verification import completed_run_exists


async def run_batch(
    config: dict[str, Any],
    *,
    runs_dir: Path | None = None,
    openrouter_factory: Callable[[], Any] | None = None,
) -> Path:
    batch_id = str(config.get("batch_id") or config.get("output_dir") or "batch")
    batch_type = str(config.get("batch_type") or "full_game")
    runs_root = resolve_repo_path(str(runs_dir)) if runs_dir else resolve_repo_root() / "runs"
    if batch_type in {"micro_suite", "mixed"}:
        # Screen the entire selection before even the full-game component can spend.
        catalog = importlib.import_module("monopoly_microbench.catalog")
        suite_id = str(config.get("micro_suite_id") or config.get("suite_id") or "micro-v1")
        suite = catalog.get_suite(suite_id)
        selected = config.get("scenario_ids")
        if selected is None:
            selected = suite["scenario_ids"]
        if not isinstance(selected, list) or not selected or not all(isinstance(value, str) for value in selected):
            raise ValueError("Select at least one scenario ID.")
        if len(set(selected)) != len(selected):
            raise ValueError("Duplicate scenario IDs would share the same run directory.")
        sources = catalog.preflight_selection(selected)
        model_configs = _micro_models(config)
        micro_id = str(config.get("micro_batch_id") or f"{batch_id}-micro-suite") if batch_type == "mixed" else batch_id
        model_ids = [_safe_micro_id(row["openrouter_model_id"]) for row in model_configs]
        if len(set(model_ids)) != len(model_ids):
            raise ValueError("Model IDs would share the same micro run directory.")
        # A micro run has no resume protocol. Check collisions before full games can spend.
        for name in dict.fromkeys((batch_id, micro_id)):
            directory = runs_root / "batches" / name
            if directory.exists() and any(directory.iterdir()):
                raise FileExistsError(f"Batch directory already in use: {directory}")
        for model in model_ids:
            for scenario in sources:
                target = runs_root / "micro" / f"{micro_id}-{model}-{scenario}"
                if target.exists():
                    raise FileExistsError(f"Micro run already exists: {target}")
        run_component = _run_mixed_batch if batch_type == "mixed" else _run_micro_suite_batch
        return await run_component(
            config, batch_id=batch_id, suite_id=suite_id, sources=sources,
            runs_root=runs_root, model_configs=model_configs, openrouter_factory=openrouter_factory,
        )
    seeds = [int(seed) for seed in config.get("seeds", []) if isinstance(seed, (int, float))]
    matches = int(config.get("matches", len(seeds) if seeds else 0))
    players_path = config.get("players")
    max_turns = int(config.get("max_turns", 200))
    max_trade_exchanges = int(config.get("max_trade_exchanges", 20))
    max_auction_actions = int(config.get("max_auction_actions", 200))
    players_file = (
        resolve_repo_path(str(players_path))
        if players_path
        else default_players_config_path()
    )

    if matches <= 0:
        raise ValueError("Batch matches must be >= 1.")
    if not seeds:
        raise ValueError("Batch config must include a non-empty seeds list.")

    players = build_player_configs(requested_players=None, config_path=players_file)
    factory = openrouter_factory or OpenRouterClient
    seat_mode = str(config.get("seat_permutation") or DEFAULT_SEAT_MODE)
    batch_seed = int(config.get("batch_seed") or seeds[0])
    normalized_config = normalized_batch_config(
        {
            **config,
            "matches": matches,
            "seeds": seeds,
            "players": str(players_file),
            "seat_permutation": seat_mode,
            "batch_seed": batch_seed,
            "max_turns": max_turns,
        },
        batch_id=batch_id,
        runs_root=runs_root,
    )
    paths = batch_paths(runs_root, batch_id)
    specs = build_batch_run_specs(
        batch_id=batch_id,
        seeds=seeds,
        matches=matches,
        players=players,
        seat_mode=seat_mode,
        batch_seed=batch_seed,
        max_turns=max_turns,
        max_trade_exchanges=max_trade_exchanges,
        max_auction_actions=max_auction_actions,
    )
    run_entries = _existing_runs(paths["run_index"], runs_root, specs, resume=normalized_config["resume"])
    seen_run_ids = {entry["run_id"] for entry in run_entries}
    budget_stop_reason = should_stop_for_budget(normalized_config, run_entries)
    prior_budget = read_json_object(paths["budget_report"]) if run_entries else {}
    if run_entries:
        # A later provider quote cannot stand in for the original launch price.
        pricing_snapshot = read_json_object(paths["model_pricing_snapshot"])
        credits_before = _dict(prior_budget.get("credits_before"))
    else:
        metadata_client = factory()
        pricing_snapshot = await _openrouter_metadata_snapshot(metadata_client, method_name="get_models")
        credits_before = await _openrouter_metadata_snapshot(metadata_client, method_name="get_credits")
        await _maybe_close(metadata_client)
    write_batch_static_artifacts(
        paths=paths,
        config=normalized_config,
        players=players,
        specs=specs,
        pricing_snapshot=pricing_snapshot,
        credits_before=credits_before,
    )

    def publish(credits_after: dict[str, Any]) -> None:
        write_batch_dynamic_artifacts(
            paths=paths, config=normalized_config, run_entries=run_entries,
            credits_before=credits_before, credits_after=credits_after, budget_stop_reason=budget_stop_reason,
        )

    for spec in specs:
        if budget_stop_reason:
            break
        if spec.run_id in seen_run_ids:
            continue
        run_files = init_run_files(runs_root, spec.run_id)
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
        credits_client = factory()
        credits_after = await _openrouter_metadata_snapshot(credits_client, method_name="get_credits")
        await _maybe_close(credits_client)
    else:
        credits_after = _dict(prior_budget.get("credits_after"))
    publish(credits_after)

    return paths["run_index_jsonl"]


async def _run_mixed_batch(
    config: dict[str, Any],
    *,
    batch_id: str,
    suite_id: str,
    sources: dict[str, bytes],
    runs_root: Path,
    model_configs: list[dict[str, Any]],
    openrouter_factory: Callable[[], Any] | None,
) -> Path:
    parent_dir = runs_root / "batches" / batch_id
    micro_id = str(config.get("micro_batch_id") or f"{batch_id}-micro-suite")
    full_id = str(config.get("full_game_batch_id") or f"{batch_id}-full-game")
    if len({batch_id, micro_id, full_id}) != 3:
        raise ValueError("Mixed batch components require distinct batch IDs.")
    parent_dir.mkdir(parents=True, exist_ok=True)
    component_entries: list[dict[str, Any]] = []
    full_budget = None
    if config.get("seeds"):
        full_config = {
            **config,
            "batch_type": "full_game",
            "batch_id": full_id,
        }
        full_index = await run_batch(full_config, runs_dir=runs_root, openrouter_factory=openrouter_factory)
        full_budget = json.loads((full_index.parent / "budget_report.json").read_bytes())
        component_entries.append({"component_type": "full_game", "run_index_jsonl": str(full_index)})
    micro_config = {
        **config,
        "batch_type": "micro_suite",
        "batch_id": micro_id,
    }
    micro_index = await _run_micro_suite_batch(
        micro_config,
        batch_id=micro_config["batch_id"],
        suite_id=suite_id,
        sources=sources,
        full_budget=full_budget,
        runs_root=runs_root,
        model_configs=model_configs,
        openrouter_factory=openrouter_factory,
    )
    component_entries.append({"component_type": "micro_suite", "run_index_jsonl": str(micro_index)})
    parent_index = parent_dir / "run_index.jsonl"
    write_jsonl(parent_index, component_entries)
    _write_json(
        parent_dir / "batch_config.json",
        {
            "schema_version": "v1",
            "batch_protocol_version": "batch_protocol_v1",
            "batch_id": batch_id,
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

    metadata_client = (openrouter_factory or OpenRouterClient)()
    pricing_snapshot = await _openrouter_metadata_snapshot(metadata_client, method_name="get_models")
    credits_before = await _openrouter_metadata_snapshot(metadata_client, method_name="get_credits")
    await _maybe_close(metadata_client)
    _write_json(paths["model_pricing_snapshot"], pricing_snapshot)

    result_entries: list[dict[str, Any]] = []
    usage = _MicroUsage()
    budget_stop_reason = usage.stop_reason(normalized_config, full_budget)
    factory = openrouter_factory or OpenRouterClient
    continue_on_failure = bool(config.get("continue_on_failure", False))
    for model_config in model_configs:
        model_id = str(model_config["openrouter_model_id"])
        reasoning = model_config.get("reasoning") if isinstance(model_config.get("reasoning"), dict) else None
        for scenario_id in selected_scenarios:
            if budget_stop_reason:
                break
            run_id = f"{batch_id}-{_safe_micro_id(model_id)}-{scenario_id}"
            failure = None
            try:
                result = await micro_runner.run_fixture(
                    micro_runner.MicroRunConfig(
                        scenario_id=scenario_id,
                        openrouter_model_id=model_id,
                        prompt_condition=prompt_condition,
                        reasoning=reasoning,
                        run_id=run_id,
                    ),
                    json.loads(sources[scenario_id]),
                    runs_dir=runs_root,
                    openrouter_factory=factory,
                )
                status = "completed"
                error = None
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
                "reasoning": reasoning,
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
    credits_client = factory()
    credits_after = await _openrouter_metadata_snapshot(credits_client, method_name="get_credits")
    await _maybe_close(credits_client)
    _write_micro_batch_dynamic(paths, normalized_config, result_entries, usage, credits_before, credits_after, budget_stop_reason)
    return paths["run_index_jsonl"]


async def _openrouter_metadata_snapshot(client: Any, *, method_name: str) -> dict[str, Any]:
    method = getattr(client, method_name, None)
    if method is None:
        return {
            "schema_version": "v1",
            "source": f"openrouter_{method_name}",
            "status": "unavailable",
            "reason": f"client_has_no_{method_name}",
        }
    result = await method()
    return {
        "schema_version": "v1",
        "source": f"openrouter_{method_name}",
        "status": "ok" if getattr(result, "ok", False) else "error",
        "status_code": getattr(result, "status_code", None),
        "request_id": getattr(result, "request_id", None),
        "error": getattr(result, "error", None),
        "error_type": getattr(result, "error_type", None),
        "data": getattr(result, "response_json", None),
    }


async def _maybe_close(client: Any) -> None:
    close = getattr(client, "aclose", None)
    if close is not None:
        await close()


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
        # Older run IDs did not distinguish provider or reasoning controls.
        players = config.get("players")
        if not isinstance(players, list) or len(players) != len(spec.players) or any(
            not isinstance(row, dict) or row.get("reasoning") != player.reasoning or row.get("provider") != player.provider
            for row, player in zip(players, spec.players)
        ):
            raise ValueError(f"Run configuration missing or changed: {run_dir}")
        if previous and previous["status"] == "failed" and (run_dir / "failure.json").is_file():
            entries.append(build_run_entry(spec=spec, run_dir=run_dir, status="failed", error=previous.get("error")))
        elif completed_run_exists(run_dir):
            entries.append(build_run_entry(spec=spec, run_dir=run_dir, status="completed"))
        else:
            raise ValueError(f"Run evidence is incomplete or inconsistent: {run_dir}")
    if prior:
        raise ValueError("Existing batch contains runs outside the requested plan.")
    return entries


def _micro_models(config: dict[str, Any]) -> list[dict[str, Any]]:
    values = config.get("model_ids", config.get("models"))
    if values is None:
        players_path = config.get("players")
        players_file = resolve_repo_path(str(players_path)) if players_path else default_players_config_path()
        return [
            {
                "openrouter_model_id": player.openrouter_model_id,
                "model_display_name": player.model_display_name,
                "reasoning": player.reasoning,
            }
            for player in build_player_configs(requested_players=None, config_path=players_file)
        ]
    if not isinstance(values, list) or not values:
        raise ValueError("Micro-suite batch requires at least one model id.")
    models = []
    for value in values:
        entry = _dict(value)
        model_id = value if isinstance(value, str) else (
            entry.get("openrouter_model_id") or entry.get("model_id") or entry.get("id")
        )
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError("Invalid micro-suite model id.")
        reasoning = entry.get("reasoning") if isinstance(entry.get("reasoning"), dict) else config.get("reasoning")
        model = {"openrouter_model_id": model_id, "reasoning": _dict(reasoning) or None}
        if entry:
            model["model_display_name"] = entry.get("model_display_name") or entry.get("display_name")
        models.append(model)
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
        tokens = self.totals["total_tokens"]
        complete = self.totals["cost"] is not None
        if full_budget is not None:
            known += full_budget["known_cost_subtotal"]
            tokens += full_budget["total_actual_tokens"]
            complete = complete and full_budget["cost_coverage"] == "complete"
        reason = recorded_cost_stop(config["cost_budget"], round(known, 10), complete=complete)
        if reason:
            return reason
        token_budget = config.get("token_budget")
        if isinstance(token_budget, (int, float)) and tokens >= int(token_budget):
            return f"actual_tokens_{tokens}_meets_or_exceeds_budget_{int(token_budget)}"
        return None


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
    _write_json(paths["usage_summary"], {
        "schema_version": "v1", "usage_accounting_version": "micro_batch_usage_summary_v1", **source,
        "total_tokens": totals["total_tokens"], "total_cost": totals["cost"],
    })
    _write_json(paths["token_report"], {
        "schema_version": "v1", "usage_accounting_version": "micro_batch_token_report_v1", **source,
        "totals": totals, **groups,
    })
    _write_json(paths["cost_report"], {
        "schema_version": "v1", "usage_accounting_version": "micro_batch_cost_report_v1", **source,
        "total_actual_cost": totals["cost"], **groups,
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
            "stop_reason": budget_stop_reason,
            "credits_before": credits_before,
            "credits_after": credits_after,
            "source": "openrouter_actuals_only",
            "local_tokenizer_estimates_used": False,
        },
    )
    _write_json(paths["batch_manifest"], _micro_batch_manifest(config, entries, paths))
    _write_json(paths["artifact_manifest"], _simple_artifact_manifest(paths))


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
        if key in {"cost", "known_cost_subtotal"}:
            continue
        value = nonnegative_amount(totals.get(key))
        if value is not None:
            row[key] = int(value)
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
        if key == "cost":
            # One unknown run cost makes the aggregate unknown; known_cost_subtotal keeps the rest.
            target[key] = None if value is None or target.get(key) is None else float(target[key]) + float(value)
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


def _simple_artifact_manifest(paths: dict[str, Path]) -> dict[str, Any]:
    batch_dir = paths["batch_dir"]
    artifacts = []
    for label, path in sorted(paths.items()):
        if label == "batch_dir":
            continue
        artifacts.append({"label": label, "path": str(path), "exists": path.exists()})
    return {
        "schema_version": "v1",
        "manifest_version": "batch_artifact_manifest_v1",
        "batch_dir": str(batch_dir),
        "artifacts": artifacts,
    }


def _safe_micro_id(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in {"-", "_", "."} else "_" for ch in value) or "model"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=True), encoding="utf-8")


def _load_config(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m monopoly_arena.batch_run")
    parser.add_argument("--config", type=str, required=True)
    parser.add_argument("--runs-dir", type=str, default=None)
    args = parser.parse_args(argv)

    config_path = resolve_repo_path(args.config)
    runs_dir = resolve_repo_path(args.runs_dir) if args.runs_dir else None
    config = _load_config(config_path)
    asyncio.run(run_batch(config, runs_dir=runs_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
