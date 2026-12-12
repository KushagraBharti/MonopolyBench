from __future__ import annotations

import asyncio
import copy
from collections.abc import Iterator
from contextlib import contextmanager
import time
from typing import Any

from monopoly_telemetry import RunFiles, write_usage_artifacts

from .decision_resolver import DecisionResolutionOutcome, SharedDecisionResolver
from .fixture_validation import validate_fixture_action
from .micro_scenarios import require_valid_reference, validate_micro_scenario
from .player_config import PlayerConfig
from .prompting import PromptMemory, build_space_key_by_index


@contextmanager
def record_micro_run(files: RunFiles, scenario: dict[str, Any]) -> Iterator[None]:
    """Retain received charges even on cancellation, scoring or client-close failure."""
    files.write_json_artifact(files.run_dir / "scenario.json", scenario)
    files.write_snapshot(scenario["decision_point"]["state"])
    try:
        yield
    except (Exception, asyncio.CancelledError) as exc:
        files.write_json_artifact(files.run_dir / "failure.json", {
            "run_id": files.run_id, "error": str(exc) or type(exc).__name__, "complete": False,
        })
        raise
    finally:
        if files.decisions_path.exists():
            write_usage_artifacts(files)


async def resolve_micro_decision(
    decision: dict[str, Any], player: PlayerConfig, client: Any, files: RunFiles,
) -> tuple[DecisionResolutionOutcome, dict[str, Any]]:
    space_keys = build_space_key_by_index()
    resolver = SharedDecisionResolver(
        rules_validator=validate_fixture_action, openrouter=client, run_files=files,
        prompt_memory=PromptMemory(space_key_by_index=space_keys), space_key_by_index=space_keys,
    )

    async def log_writer(entry: dict[str, Any]) -> None:
        files.write_decision(entry)

    outcome = await resolver.resolve_decision(decision=decision, player_config=player, log_writer=log_writer)
    resolved = resolver.build_decision_log_entry(
        decision=decision, player_config=player, phase="decision_resolved",
        action=outcome.action, attempts=outcome.attempts, retry_used=outcome.retry_used,
        fallback_used=outcome.fallback_used, fallback_reason=outcome.fallback_reason,
        applied=False, sequence_meta=outcome.sequence_meta,
    )
    files.write_decision(resolved)
    return outcome, resolved


class MicroRunner:
    def __init__(
        self,
        *,
        scenario: dict[str, Any],
        player_config: PlayerConfig,
        run_id: str,
        openrouter: Any,
        run_files: RunFiles,
    ) -> None:
        self._scenario = copy.deepcopy(scenario)
        self._player_config = player_config
        self._run_id = run_id
        self._openrouter = openrouter
        self._run_files = run_files

    def prepare_scenario(self) -> dict[str, Any]:
        scenario = copy.deepcopy(self._scenario)
        scenario["run_id"] = self._run_id
        decision = scenario["decision_point"]
        decision["run_id"] = self._run_id
        decision["state"]["run_id"] = self._run_id
        return scenario

    async def run(self) -> dict[str, Any]:
        validate_micro_scenario(self._scenario)
        require_valid_reference(self._scenario)
        scenario = self.prepare_scenario()
        decision = scenario["decision_point"]

        if self._player_config.player_id != decision["player_id"] or self._run_files.run_id != self._run_id:
            raise ValueError("Micro player and run IDs must match the scenario and artifact directory")
        files = self._run_files
        if files.run_dir.exists() and any(path.is_file() for path in files.run_dir.rglob("*")):
            raise FileExistsError(f"Micro run already exists: {files.run_dir}")
        with record_micro_run(files, scenario):
            outcome, resolved_entry = await resolve_micro_decision(decision, self._player_config, self._openrouter, files)
        self._run_files.write_action(
            {
                "decision_id": decision["decision_id"],
                "actor_player_id": decision["player_id"],
                "decision_type": decision["decision_type"],
                "turn_index": decision["turn_index"],
                "action": outcome.action,
                "decision_meta": outcome.decision_meta,
            }
        )

        summary = {
            "run_id": self._run_id,
            "mode": "micro",
            "scenario_id": scenario["scenario_id"],
            "suite_id": scenario["suite_id"],
            "category": scenario["category"],
            "title": scenario["title"],
            "description": scenario["description"],
            "tags": scenario["tags"],
            "focal_player_id": scenario["focal_player_id"],
            "decision_id": decision["decision_id"],
            "decision_type": decision["decision_type"],
            "player": {
                "player_id": self._player_config.player_id,
                "name": self._player_config.name,
                "openrouter_model_id": self._player_config.openrouter_model_id,
                "model_display_name": self._player_config.model_display_name,
                "reasoning": self._player_config.reasoning,
            },
            "result": {
                "retry_used": outcome.retry_used,
                "fallback_used": outcome.fallback_used,
                "fallback_reason": outcome.fallback_reason,
                "final_action": outcome.action,
                "request_start_ms": resolved_entry.get("request_start_ms"),
                "response_end_ms": resolved_entry.get("response_end_ms"),
                "latency_ms": resolved_entry.get("latency_ms"),
            },
        }
        self._run_files.write_summary(summary)
        return {
            "scenario": scenario,
            "decision": decision,
            "outcome": outcome,
            "summary": summary,
        }

    async def aclose(self) -> None:
        close = getattr(self._openrouter, "aclose", None)
        if close is None:
            return
        result = close()
        if asyncio.iscoroutine(result):
            await result


def generate_micro_run_id(*, scenario_id: str, model_id: str) -> str:
    ts_ms = int(time.time() * 1000)
    safe_scenario = "".join(ch if ch.isalnum() or ch in {"-", "_", "."} else "-" for ch in scenario_id)
    safe_model = "".join(ch if ch.isalnum() or ch in {"-", "_", "."} else "-" for ch in model_id)
    return f"micro-{safe_scenario}-{safe_model}-{ts_ms}"
