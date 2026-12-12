from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from monopoly_arena import OpenRouterClient, build_single_player_config
from monopoly_arena.decision_resolver import SharedDecisionResolver
from monopoly_arena.fixture_validation import validate_fixture_action
from monopoly_arena.prompting import PromptMemory, build_space_key_by_index
from monopoly_telemetry import (
    build_experiment_manifest,
    build_review_cost_aggregate,
    usage_calls_jsonl,
    write_experiment_review_artifacts,
    write_usage_artifacts,
)
from monopoly_telemetry.writer_jsonl import append_jsonl, atomic_write_text, write_jsonl

from .api_models import MicroBatchRequest
from .artifacts import batch_dir, compact_result_for_jsonl, micro_run_files
from .catalog import get_suite, load_scenario, preflight_selection
from .paths import default_runs_dir
from .scorer import score_action


@dataclass(frozen=True)
class MicroRunConfig:
    scenario_id: str
    openrouter_model_id: str | None = None
    name: str | None = None
    reasoning: dict[str, Any] | None = None
    prompt_condition: str = "live_game"
    run_id: str | None = None
    provider: dict[str, Any] | None = None


async def run_scenario(
    config: MicroRunConfig,
    *,
    runs_dir: Path | None = None,
    openrouter_factory: Callable[[], Any] = OpenRouterClient,
) -> dict[str, Any]:
    scenario = load_scenario(config.scenario_id)
    fixture_errors = validate_fixture_action(scenario["decision_point"], scenario["reference_policy"]["action"])
    if fixture_errors:
        raise ValueError(f"Quarantined legacy fixture {config.scenario_id}: {fixture_errors}")
    return await run_fixture(config, scenario, runs_dir=runs_dir, openrouter_factory=openrouter_factory)


async def run_fixture(
    config: MicroRunConfig,
    scenario: dict[str, Any],
    *,
    runs_dir: Path | None,
    openrouter_factory: Callable[[], Any],
) -> dict[str, Any]:
    """Execute a private copy of a fixture already screened by the caller."""
    decision = scenario["decision_point"]
    focal_player_id = scenario["focal_player_id"]
    focal_name = next(
        (player.get("name") for player in decision["state"]["players"] if player["player_id"] == focal_player_id),
        focal_player_id,
    )
    player_config = build_single_player_config(
        player_id=focal_player_id,
        name=config.name or str(focal_name),
        openrouter_model_id=config.openrouter_model_id,
        system_prompt=_system_prompt_for_condition(config.prompt_condition),
        reasoning=config.reasoning,
        provider=config.provider,
    )
    run_id = config.run_id or generate_micro_run_id(
        scenario_id=scenario["scenario_id"],
        model_id=player_config.openrouter_model_id,
        prompt_condition=config.prompt_condition,
    )
    run_files = micro_run_files(runs_dir or default_runs_dir(), run_id)
    scenario.update(run_id=run_id, prompt_condition=config.prompt_condition)
    decision["run_id"] = decision["state"]["run_id"] = run_id
    run_files.write_json_artifact(run_files.run_dir / "scenario.json", scenario)
    run_files.write_snapshot(decision["state"])

    client = openrouter_factory()
    space_keys = build_space_key_by_index()
    resolver = SharedDecisionResolver(
        rules_validator=validate_fixture_action,
        openrouter=client,
        run_files=run_files,
        prompt_memory=PromptMemory(space_key_by_index=space_keys),
        space_key_by_index=space_keys,
    )

    async def log_writer(entry: dict[str, Any]) -> None:
        run_files.write_decision(entry)

    try:
        outcome = await resolver.resolve_decision(decision=decision, player_config=player_config, log_writer=log_writer)
        run_files.write_decision(
            resolver.build_decision_log_entry(
                decision=decision,
                player_config=player_config,
                phase="decision_resolved",
                action=outcome.action,
                attempts=outcome.attempts,
                retry_used=outcome.retry_used,
                fallback_used=outcome.fallback_used,
                fallback_reason=outcome.fallback_reason,
                applied=False,
                sequence_meta=outcome.sequence_meta,
            )
        )
        if outcome.fallback_used:
            raise RuntimeError(f"Micro model run failed without a valid action: {outcome.fallback_reason or 'fallback_used'}")
    except (Exception, asyncio.CancelledError) as exc:
        run_files.write_json_artifact(run_files.run_dir / "failure.json", {
            "run_id": run_id, "error": str(exc) or type(exc).__name__, "complete": False,
        })
        write_usage_artifacts(run_files)
        raise
    finally:
        close = getattr(client, "aclose", None)
        if close is not None:
            maybe = close()
            if asyncio.iscoroutine(maybe):
                await maybe
    action = outcome.action
    latency_ms = _latency_from_attempts(outcome.attempts)

    run_files.write_action(
        {
            "decision_id": decision["decision_id"],
            "actor_player_id": focal_player_id,
            "decision_type": decision["decision_type"],
            "turn_index": decision["turn_index"],
            "action": action,
            "prompt_condition": config.prompt_condition,
        }
    )
    score = score_action(scenario, action, fallback_used=bool(outcome.fallback_used))
    result = {
        "schema_version": "v1",
        "run_id": run_id,
        "suite_id": scenario["suite_id"],
        "scenario_id": scenario["scenario_id"],
        "category": scenario["category"],
        "model": {
            "openrouter_model_id": player_config.openrouter_model_id,
            "model_display_name": player_config.model_display_name,
            "reasoning": player_config.reasoning,
            "provider": player_config.provider,
        },
        "prompt_condition": config.prompt_condition,
        "outcome": {
            "action": action,
            "retry_used": bool(outcome.retry_used),
            "fallback_used": bool(outcome.fallback_used),
            "fallback_reason": outcome.fallback_reason,
            "latency_ms": latency_ms,
        },
        "score": score,
    }
    run_files.write_json_artifact(run_files.run_dir / "result.json", result)
    summary = {
        "run_id": run_id,
        "mode": "micro",
        "scenario_id": scenario["scenario_id"],
        "suite_id": scenario["suite_id"],
        "category": scenario["category"],
        "title": scenario["title"],
        "description": scenario["description"],
        "tags": scenario["tags"],
        "focal_player_id": focal_player_id,
        "decision_id": decision["decision_id"],
        "decision_type": decision["decision_type"],
        "prompt_condition": config.prompt_condition,
        "player": {
            "player_id": player_config.player_id,
            "name": player_config.name,
            "openrouter_model_id": player_config.openrouter_model_id,
            "model_display_name": player_config.model_display_name,
            "reasoning": player_config.reasoning,
            "provider": player_config.provider,
        },
        "result": {
            "retry_used": bool(outcome.retry_used),
            "fallback_used": bool(outcome.fallback_used),
            "fallback_reason": outcome.fallback_reason,
            "final_action": action,
            "latency_ms": latency_ms,
            "score": score,
        },
    }
    run_files.write_summary(summary)
    write_usage_artifacts(run_files)
    run_files.write_json_artifact(
        run_files.pricing_snapshot_path,
        {
            "schema_version": "v1",
            "source": "openrouter_get_models",
            "status": "unavailable",
            "reason": "micro_run_resolver_closed_before_metadata_snapshot",
        },
    )
    write_experiment_review_artifacts(
        run_files,
        benchmark_tracks=["micro_decision_suite"],
        models=[player_config.to_status()],
        reasoning_policy=player_config.reasoning,
        batch_type="micro_single",
    )
    run_files.write_artifact_manifest()
    return result


async def run_suite(
    suite_id: str,
    *,
    model_id: str | None = None,
    prompt_condition: str = "live_game",
    reasoning: dict[str, Any] | None = None,
    runs_dir: Path | None = None,
    openrouter_factory: Callable[[], Any] = OpenRouterClient,
) -> list[dict[str, Any]]:
    suite = get_suite(suite_id)
    selected = preflight_selection(suite["scenario_ids"])
    results: list[dict[str, Any]] = []
    for scenario_id in suite["scenario_ids"]:
        results.append(
            await run_fixture(
                MicroRunConfig(
                    scenario_id=scenario_id,
                    openrouter_model_id=model_id,
                    prompt_condition=prompt_condition,
                    reasoning=reasoning,
                ),
                json.loads(selected[scenario_id]),
                runs_dir=runs_dir,
                openrouter_factory=openrouter_factory,
            )
        )
    return results


class MicroBatch:
    """One preflight, journal and cost ledger for CLI, TUI and streaming batches."""

    def __init__(self, request: MicroBatchRequest, root: Path, *, continue_on_failure: bool = False):
        suite = get_suite(request.suite_id)
        self.selected = request.scenario_ids if request.scenario_ids is not None else suite["scenario_ids"]
        if not request.openrouter_model_ids or any(not m.strip() for m in request.openrouter_model_ids):
            raise ValueError("At least one OpenRouter model id is required.")
        if not self.selected:
            raise ValueError("Select at least one scenario.")
        _system_prompt_for_condition(request.prompt_condition)
        self._sources = preflight_selection(self.selected)
        self.request = request
        self.root = root
        self.batch_id = f"micro-batch-{request.suite_id}-{time.time_ns()}"
        self.out_dir = batch_dir(root, self.batch_id)
        self.results: list[dict[str, Any]] = []
        self.failures: list[dict[str, Any]] = []
        self.continue_on_failure = continue_on_failure
        self._entries: list[dict[str, Any]] = []
        self.work = [(scenario, model) for model in request.openrouter_model_ids for scenario in self.selected]
        config: dict[str, Any] = {
            "batch_id": self.batch_id,
            "suite_id": request.suite_id,
            "model_ids": request.openrouter_model_ids,
            "prompt_condition": request.prompt_condition,
            "scenario_ids": self.selected,
            "reasoning": request.reasoning,
        }
        if continue_on_failure:
            config["continue_on_failure"] = True
        self._write("config.json", config)
        self._write("experiment_manifest.json", build_experiment_manifest(
            experiment_id=self.batch_id,
            benchmark_tracks=["micro_suite"],
            models=[{"openrouter_model_id": m, "reasoning": request.reasoning} for m in request.openrouter_model_ids],
            reasoning_policy=request.reasoning,
            batch_type="micro_suite",
            run_count=len(self.work),
        ))

    def _write(self, filename: str, data: dict[str, Any]) -> None:
        atomic_write_text(self.out_dir / filename, json.dumps(data, indent=2, ensure_ascii=True))

    async def run_one(self, scenario_id: str, model: str, factory: Callable[[], Any]) -> dict[str, Any] | None:
        run_id = generate_micro_run_id(
            scenario_id=scenario_id, model_id=model, prompt_condition=self.request.prompt_condition,
        )
        # Preserve submission order for accounting, even when concurrent requests finish out of order.
        entry: dict[str, Any] = {
            "run_id": run_id, "run_index": len(self._entries), "scenario_id": scenario_id, "model_id": model,
            "run_dir": str(self.root / "micro" / run_id),
        }
        self._entries.append(entry)
        try:
            result = await run_fixture(
                MicroRunConfig(
                    scenario_id=scenario_id, openrouter_model_id=model, run_id=run_id,
                    prompt_condition=self.request.prompt_condition, reasoning=self.request.reasoning,
                ),
                json.loads(self._sources[scenario_id]),
                runs_dir=self.root, openrouter_factory=factory,
            )
        except (Exception, asyncio.CancelledError) as exc:
            failure = {"scenario_id": scenario_id, "model": model, "run_id": run_id,
                       "error": str(exc) or type(exc).__name__}
            entry.update(status="failed", error=failure["error"])
            self.failures.append(failure)
            append_jsonl(self.out_dir / "failures.jsonl", failure)
            if not self.continue_on_failure or isinstance(exc, (asyncio.CancelledError, OSError)):
                raise
            return None
        entry.update(status="completed", result=result)
        self.results.append(result)
        append_jsonl(self.out_dir / "results.jsonl", compact_result_for_jsonl(result))
        return result

    def write_usage(self) -> None:
        aggregate = build_review_cost_aggregate(batch_id=self.batch_id, batch_type="micro_suite", entries=self._entries)
        self._write("review_cost_aggregate.json", aggregate)
        write_jsonl(self.out_dir / "review_cost_calls.jsonl", usage_calls_jsonl(aggregate))

    def finish(self) -> dict[str, Any]:
        leaderboard = build_leaderboard(self.results)
        if self.failures:
            leaderboard["failed_by_model"] = dict(Counter(item["model"] for item in self.failures))
        self.write_usage()
        self._write("category_breakdown.json", leaderboard["category_breakdown"])
        self._write("leaderboard.json", leaderboard)
        return {"batch_id": self.batch_id, "leaderboard": leaderboard}


async def run_batch(
    *,
    suite_id: str,
    model_ids: list[str],
    prompt_condition: str = "live_game",
    reasoning: dict[str, Any] | None = None,
    scenario_ids: list[str] | None = None,
    runs_dir: Path | None = None,
    openrouter_factory: Callable[[], Any] = OpenRouterClient,
) -> dict[str, Any]:
    batch = MicroBatch(MicroBatchRequest(
        suite_id=suite_id, openrouter_model_ids=model_ids, prompt_condition=prompt_condition,
        reasoning=reasoning, scenario_ids=scenario_ids,
    ), runs_dir or default_runs_dir())
    try:
        for scenario_id, model in batch.work:
            await batch.run_one(scenario_id, model, openrouter_factory)
    except (Exception, asyncio.CancelledError):
        batch.write_usage()
        raise
    return batch.finish()


async def run_batch_with_progress(
    *,
    suite_id: str,
    model_id: str,
    prompt_condition: str = "live_game",
    reasoning: dict[str, Any] | None = None,
    scenario_ids: list[str] | None = None,
    runs_dir: Path | None = None,
    openrouter_factory: Callable[[], Any] = OpenRouterClient,
    progress_callback: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
) -> dict[str, Any]:
    batch = MicroBatch(MicroBatchRequest(
        suite_id=suite_id, openrouter_model_ids=[model_id], prompt_condition=prompt_condition,
        reasoning=reasoning, scenario_ids=scenario_ids,
    ), runs_dir or default_runs_dir(), continue_on_failure=True)
    common = {"batch_id": batch.batch_id, "total": len(batch.work)}
    await _emit_progress(progress_callback, {**common, "event": "batch_started", "suite_id": suite_id, "model": model_id})
    for index, (scenario_id, model) in enumerate(batch.work, start=1):
        info = {**common, "scenario_id": scenario_id, "index": index}
        await _emit_progress(progress_callback, {**info, "event": "scenario_started"})
        result = await batch.run_one(scenario_id, model, openrouter_factory)
        if result is None:
            await _emit_progress(progress_callback, {**info, "event": "scenario_failed", "failure": batch.failures[-1]})
        else:
            await _emit_progress(progress_callback, {**info, "event": "scenario_completed", "result": result})
    output = batch.finish()
    await _emit_progress(progress_callback, {
        **common, "event": "batch_completed", "completed": len(batch.results),
        "failed": len(batch.failures), "leaderboard": output["leaderboard"],
    })
    return {**output, "results": batch.results, "failures": batch.failures}


def get_run(run_id: str, *, runs_dir: Path | None = None) -> dict[str, Any]:
    run_dir = (runs_dir or default_runs_dir()) / "micro" / run_id
    if not run_dir.exists():
        raise FileNotFoundError(run_id)
    payload = {
        "run_id": run_id,
        "summary": json.loads((run_dir / "summary.json").read_text(encoding="utf-8")),
        "scenario": json.loads((run_dir / "scenario.json").read_text(encoding="utf-8")),
        "result": json.loads((run_dir / "result.json").read_text(encoding="utf-8")),
        "decision_bundle": None,
        "artifact_paths": _artifact_paths(run_dir),
    }
    decisions = _read_jsonl(run_dir / "decisions.jsonl")
    resolved = next((entry for entry in reversed(decisions) if entry.get("phase") == "decision_resolved"), None)
    if resolved is not None:
        payload["decision_bundle"] = {
            "decision_id": resolved["decision_id"],
            "decision_type": resolved["decision_type"],
            "final_action": resolved.get("final_action"),
            "retry_used": resolved.get("retry_used"),
            "fallback_used": resolved.get("fallback_used"),
            "fallback_reason": resolved.get("fallback_reason"),
            "timing": {"latency_ms": resolved.get("latency_ms")},
            "attempts": resolved.get("attempts", []),
        }
    else:
        payload["decision_bundle"] = {
            "decision_id": payload["scenario"]["decision_point"]["decision_id"],
            "decision_type": payload["scenario"]["decision_point"]["decision_type"],
            "final_action": payload["result"]["outcome"]["action"],
            "retry_used": payload["result"]["outcome"]["retry_used"],
            "fallback_used": payload["result"]["outcome"]["fallback_used"],
            "fallback_reason": payload["result"]["outcome"]["fallback_reason"],
            "timing": {"latency_ms": payload["result"]["outcome"]["latency_ms"]},
            "attempts": [],
        }
    return payload


def get_batch(batch_id: str, *, runs_dir: Path | None = None) -> dict[str, Any]:
    path = (runs_dir or default_runs_dir()) / "micro_batches" / batch_id
    if not path.exists():
        raise FileNotFoundError(batch_id)
    return {
        "batch_id": batch_id,
        "config": json.loads((path / "config.json").read_text(encoding="utf-8")),
        "leaderboard": json.loads((path / "leaderboard.json").read_text(encoding="utf-8")),
        "results": _read_jsonl(path / "results.jsonl"),
        "failures": _read_jsonl(path / "failures.jsonl"),
    }


def get_batch_leaderboard(batch_id: str, *, runs_dir: Path | None = None) -> dict[str, Any]:
    return json.loads(((runs_dir or default_runs_dir()) / "micro_batches" / batch_id / "leaderboard.json").read_bytes())


def export_batch(batch_id: str, *, fmt: str, out: Path, runs_dir: Path | None = None) -> Path:
    batch = get_batch(batch_id, runs_dir=runs_dir)
    rows = batch["results"]
    out.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "jsonl":
        out.write_text("\n".join(json.dumps(row, ensure_ascii=True) for row in rows) + "\n", encoding="utf-8")
        return out
    if fmt != "csv":
        raise ValueError("Export format must be csv or jsonl.")
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=sorted({key for row in rows for key in row}))
        writer.writeheader()
        writer.writerows(rows)
    return out


def score_run(run_id: str, *, runs_dir: Path | None = None, write: bool = False) -> dict[str, Any]:
    detail = get_run(run_id, runs_dir=runs_dir)
    scenario = detail["scenario"]
    action = detail["result"]["outcome"]["action"]
    score = score_action(scenario, action, fallback_used=bool(detail["result"]["outcome"].get("fallback_used")))
    if write:
        run_dir = (runs_dir or default_runs_dir()) / "micro" / run_id
        result = detail["result"]
        result["score"] = score
        (run_dir / "result.json").write_text(json.dumps(result, separators=(",", ":"), ensure_ascii=True), encoding="utf-8")
    return {"run_id": run_id, "score": score}


def build_leaderboard(results: list[dict[str, Any]]) -> dict[str, Any]:
    by_model: dict[str, list[dict[str, Any]]] = {}
    for result in results:
        by_model.setdefault(result["model"]["openrouter_model_id"], []).append(result)
    rows: list[dict[str, Any]] = []
    category_breakdown: dict[str, dict[str, Any]] = {}
    for model, items in sorted(by_model.items()):
        total = sum(float(item["score"]["total"]) for item in items)
        count = len(items)
        categories: dict[str, list[dict[str, Any]]] = {}
        for item in items:
            categories.setdefault(item["category"], []).append(item)
        cat_scores = {
            category: round(sum(float(i["score"]["total"]) for i in cat_items) / len(cat_items), 6)
            for category, cat_items in sorted(categories.items())
        }
        category_breakdown[model] = cat_scores
        rows.append(
            {
                "model": model,
                "scenario_count": count,
                "average_score": round(total / count, 6) if count else 0.0,
                "fallback_rate": round(sum(1 for item in items if item["outcome"]["fallback_used"]) / count, 6) if count else 0.0,
                "retry_rate": round(sum(1 for item in items if item["outcome"]["retry_used"]) / count, 6) if count else 0.0,
                "invalid_rate": round(sum(1 for item in items if item["score"]["label"] == "invalid") / count, 6) if count else 0.0,
                "average_latency_ms": round(
                    sum(int(item["outcome"]["latency_ms"] or 0) for item in items) / count,
                    2,
                )
                if count
                else 0.0,
                "category_scores": cat_scores,
            }
        )
    rows.sort(key=lambda row: float(row["average_score"]), reverse=True)
    return {"rows": rows, "category_breakdown": category_breakdown}


def generate_micro_run_id(*, scenario_id: str, model_id: str, prompt_condition: str = "live_game") -> str:
    safe = "".join(ch if ch.isalnum() or ch in {"-", "_", "."} else "-" for ch in f"{scenario_id}-{model_id}-{prompt_condition}")
    if len(safe) > 64:
        digest = hashlib.sha1(safe.encode("utf-8")).hexdigest()[:10]
        safe = f"{safe[:24]}-{digest}"
    return f"micro-{safe}-{time.time_ns()}"


async def _emit_progress(
    callback: Callable[[dict[str, Any]], Awaitable[None] | None] | None,
    event: dict[str, Any],
) -> None:
    if callback is None:
        return
    maybe = callback(event)
    if asyncio.iscoroutine(maybe):
        await maybe




def _latency_from_attempts(attempts: list[Any]) -> int | None:
    if not attempts:
        return None
    values = [attempt.latency_ms for attempt in attempts if getattr(attempt, "latency_ms", None) is not None]
    return sum(int(value) for value in values) if values else None


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _artifact_paths(run_dir: Path) -> dict[str, Any]:
    prompt_dir = run_dir / "prompts"
    state_dir = run_dir / "state"
    return {
        "run_dir": str(run_dir),
        "scenario": str(run_dir / "scenario.json"),
        "result": str(run_dir / "result.json"),
        "summary": str(run_dir / "summary.json"),
        "actions": str(run_dir / "actions.jsonl"),
        "decisions": str(run_dir / "decisions.jsonl"),
        "state": [str(path) for path in sorted(state_dir.glob("*.json"))] if state_dir.exists() else [],
        "prompts": [str(path) for path in sorted(prompt_dir.iterdir())] if prompt_dir.exists() else [],
    }


def _system_prompt_for_condition(prompt_condition: str) -> str | None:
    if prompt_condition != "live_game":
        raise ValueError("Micro prompt condition must be live_game.")
    return None
