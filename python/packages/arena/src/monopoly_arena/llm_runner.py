from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from typing import Any, AsyncIterable, Awaitable, Callable

from monopoly_engine import Engine, canonical_event_lines
from monopoly_telemetry.writer_jsonl import iter_jsonl_strict
from monopoly_telemetry import (
    RunFiles,
    build_summary,
    write_experiment_review_artifacts,
    write_scorecard_artifacts,
    write_trace_failure_artifacts,
    write_usage_artifacts,
)

from .openrouter_client import OpenRouterClient
from .baselines import choose_baseline_action
from .decision_resolver import (
    BillingCheck,
    DecisionResolutionAttempt,
    DecisionResolutionOutcome,
    DecisionStopped,
    SharedDecisionResolver,
    parse_tool_calls as parse_tool_calls,
    tool_call_to_action as tool_call_to_action,
    validate_decision_action as validate_decision_action,
)
from .player_config import EXPECTED_PLAYER_COUNT, PlayerConfig
from .prompting import (
    PromptMemory,
    build_space_key_by_index,
)
from .replay_verification import write_replay_verification_artifacts
from .treatment import treatment_fingerprint
from monopoly_telemetry.commit import write_commit


DecisionCallback = Callable[[dict[str, Any]], Awaitable[None]]
# Fail a run visibly instead of letting a policy loop inside one turn forever.
MAX_DECISIONS_PER_TURN = 1000


DecisionAttempt = DecisionResolutionAttempt
DecisionOutcome = DecisionResolutionOutcome


@dataclass(slots=True)
class PendingResolution:
    decision: dict[str, Any]
    outcome: DecisionOutcome


class LlmRunner:
    def __init__(
        self,
        *,
        seed: int,
        players: list[PlayerConfig],
        run_id: str,
        openrouter: OpenRouterClient | None,
        run_files: RunFiles | None = None,
        max_turns: int | None = 200,
        event_delay_s: float = 0.25,
        start_ts_ms: int = 0,
        ts_step_ms: int = 250,
        max_trade_exchanges: int = 20,
        max_auction_actions: int = 200,
        seat_assignment_metadata: dict[str, Any] | None = None,
        baseline_strategies: dict[str, str] | None = None,
        check_billing: BillingCheck | None = None,
        resume_actions: list[dict[str, Any]] | None = None,
        resume_events: list[dict[str, Any]] | None = None,
        resume_at_boundary: bool = False,
    ) -> None:
        self.run_id = run_id
        self._resume_at_boundary = resume_at_boundary
        if len(players) != EXPECTED_PLAYER_COUNT:
            raise ValueError(f"Exactly {EXPECTED_PLAYER_COUNT} players are required for LLM runs.")
        self._seed = seed
        self._players = list(players)
        self._max_turns = max_turns
        self._start_ts_ms = start_ts_ms
        self._ts_step_ms = ts_step_ms
        self._player_configs = {player.player_id: player for player in players}
        self._baseline_strategies = dict(baseline_strategies or {})
        unknown_baseline_players = set(self._baseline_strategies) - set(self._player_configs)
        if unknown_baseline_players:
            raise ValueError(f"Baseline strategies reference unknown players: {sorted(unknown_baseline_players)}")
        if openrouter is None and set(self._baseline_strategies) != set(self._player_configs):
            raise ValueError("Every non-baseline seat requires an OpenRouter client")
        self._openrouter = openrouter
        self._run_files = run_files
        if run_files is not None and (run_files.run_dir / "operator_stop.json").exists():
            raise ValueError("An operator-stopped game cannot be resumed.")
        self._stop_reason: str | None = None
        self._engine = Engine(
            seed=seed,
            players=[{"player_id": p.player_id, "name": p.name} for p in players],
            run_id=run_id,
            max_turns=max_turns,
            start_ts_ms=start_ts_ms,
            ts_step_ms=ts_step_ms,
            max_trade_exchanges=max_trade_exchanges,
            max_auction_actions=max_auction_actions,
        )
        self._event_delay_s = event_delay_s
        self._max_trade_exchanges = max_trade_exchanges
        self._max_auction_actions = max_auction_actions
        self._seat_assignment_metadata = seat_assignment_metadata or {}
        self._space_key_by_index = build_space_key_by_index()
        self._prompt_memory = PromptMemory(space_key_by_index=self._space_key_by_index)
        self._decision_resolver = SharedDecisionResolver(
            openrouter=self._openrouter,
            run_files=self._run_files,
            prompt_memory=self._prompt_memory,
            space_key_by_index=self._space_key_by_index,
            rules_validator=self._rules_validator,
            check_billing=check_billing,
        )
        self._paused = False
        self._resume_event = asyncio.Event()
        self._resume_event.set()
        self._pending_resolution: PendingResolution | None = None
        self._advance_lock = asyncio.Lock()
        self._applied_decision_ids: set[str] = set()
        self._recovered_pending_decision_id: str | None = None
        self._resumed_after_events = bool(resume_events)
        if resume_actions is not None or resume_events is not None:
            if resume_actions is None or resume_events is None:
                raise ValueError("Interrupted-run recovery requires both actions and events.")
            self._restore_interrupted_run(actions=resume_actions, expected_events=resume_events)
        else:
            self._write_static_run_artifacts()

    def request_stop(self, reason: str = "STOPPED") -> None:
        if not isinstance(reason, str) or not reason.strip() or reason in {"TURN_LIMIT", "BANKRUPTCY"}:
            raise ValueError("Invalid operator stop reason.")
        self._stop_reason = reason
        self.resume()

    def pause(self) -> None:
        self._paused = True
        self._resume_event.clear()

    def resume(self) -> None:
        self._paused = False
        self._resume_event.set()

    def is_paused(self) -> bool:
        return self._paused

    def has_pending_resolution(self) -> bool:
        return self._pending_resolution is not None

    def get_snapshot(self) -> dict[str, Any]:
        return self._engine.get_snapshot()

    def _restore_interrupted_run(
        self,
        *,
        actions: list[dict[str, Any]],
        expected_events: list[dict[str, Any]],
    ) -> None:
        replayed_events: list[dict[str, Any]] = []
        from monopoly_engine.replay import UNCAPPED_MAX_AUTO_STEPS
        max_auto_steps = UNCAPPED_MAX_AUTO_STEPS if self._max_turns is None else max(1, self._max_turns + len(self._players) + 1)

        for entry in actions:
            _, decision_events, decision, _ = self._engine.advance_until_decision(max_steps=max_auto_steps)
            replayed_events.extend(decision_events)
            if decision is None:
                raise ValueError("Interrupted-run replay could not reach the next recorded decision.")
            expected_decision_id = entry.get("decision_id")
            if isinstance(expected_decision_id, str) and decision.get("decision_id") != expected_decision_id:
                raise ValueError(
                    "Interrupted-run replay decision mismatch: "
                    f"expected {expected_decision_id}, got {decision.get('decision_id')}."
                )
            action = entry.get("action")
            if not isinstance(action, dict):
                raise ValueError("Interrupted-run replay found an invalid recorded action.")
            decision_meta = entry.get("decision_meta") if isinstance(entry.get("decision_meta"), dict) else None
            _, action_events, _, _ = self._engine.apply_action(action, decision_meta=decision_meta)
            replayed_events.extend(action_events)
            self._applied_decision_ids.add(str(decision["decision_id"]))

        pending_decision: dict[str, Any] | None = None
        at_committed_boundary = False
        if self._resume_at_boundary:
            # Cloud journals commit single engine steps; replay exactly to the last one.
            while not self._engine.is_game_over() and len(replayed_events) < len(expected_events):
                _, tail_events, pending_decision, _ = self._engine.advance_until_decision(max_steps=1)
                replayed_events.extend(tail_events)
                if not tail_events or pending_decision is not None:
                    break
        else:
            # A durable commit may end exactly at TURN_ENDED. Do not generate the
            # next turn until the normal event stream can persist its events.
            at_committed_boundary = canonical_event_lines(replayed_events) == canonical_event_lines(expected_events)
            _, _, pending_decision, _ = self._engine.advance_until_decision(max_steps=0)
            if not self._engine.is_game_over() and not at_committed_boundary:
                _, tail_events, pending_decision, _ = self._engine.advance_until_decision(max_steps=max_auto_steps)
                replayed_events.extend(tail_events)

        replayed_lines = canonical_event_lines(replayed_events)
        expected_lines = canonical_event_lines(expected_events)
        if replayed_lines != expected_lines:
            mismatch_index = next(
                (
                    index
                    for index, (actual, expected) in enumerate(zip(replayed_lines, expected_lines))
                    if actual != expected
                ),
                min(len(replayed_lines), len(expected_lines)),
            )
            raise ValueError(
                "Interrupted-run event replay mismatch at index "
                f"{mismatch_index} (replayed={len(replayed_lines)}, recorded={len(expected_lines)})."
            )
        if (pending_decision is None and not self._engine.is_game_over()
                and not self._resume_at_boundary and not at_committed_boundary):
            raise ValueError("Interrupted run has no recoverable pending decision.")
        if self._run_files is not None and self._engine.is_game_over():
            # Validate before the caller publishes any proposed journal repairs.
            self._run_files.check_terminal_snapshot(self.get_snapshot())

        for event in replayed_events:
            self._prompt_memory.update(event)
        self._recovered_pending_decision_id = str(pending_decision["decision_id"]) if pending_decision else None

    async def run(
        self,
        on_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_snapshot: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_summary: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_decision: DecisionCallback | None = None,
    ) -> None:
        event_handler = on_event
        snapshot_handler = on_snapshot
        summary_handler = on_summary
        if self._run_files is not None:
            run_files = self._run_files
            if event_handler is None:
                async def _write_event(event: dict[str, Any]) -> None:
                    run_files.write_event(event)

                event_handler = _write_event
            if snapshot_handler is None:
                async def _write_snapshot(snapshot: dict[str, Any]) -> None:
                    run_files.write_snapshot(snapshot)

                snapshot_handler = _write_snapshot
            if summary_handler is None:
                async def _write_summary(summary: dict[str, Any]) -> None:
                    run_files.write_summary(summary)

                summary_handler = _write_summary
        try:
            if self._run_files is not None:
                launch_path = self._run_files.run_dir / "launch_pricing_snapshot.json"
                # Pricing observed after play began is not launch evidence.
                if not launch_path.exists() and not self._resumed_after_events:
                    await self._write_pricing_snapshot_artifact()
                    self._run_files.write_json_artifact(launch_path, json.loads(
                        self._run_files.pricing_snapshot_path.read_text(encoding="utf-8")))
            async for event in self._event_stream(on_decision=on_decision):
                if event_handler is not None:
                    await event_handler(event)
                if snapshot_handler is not None and event["type"] in {
                    "LLM_DECISION_REQUESTED",
                    "TURN_ENDED",
                    "GAME_ENDED",
                }:
                    await snapshot_handler(self.get_snapshot())
            if snapshot_handler is not None and self._engine.is_game_over():
                # A run recovered after its terminal commit emits no new events; persist
                # the terminal state unless it is already saved.
                terminal_snapshot = self.get_snapshot()
                if self._run_files is None or not self._run_files.snapshot_exists(terminal_snapshot):
                    await snapshot_handler(terminal_snapshot)
            if self._event_delay_s > 0:
                await asyncio.sleep(self._event_delay_s)
            if summary_handler is not None:
                summary: dict[str, Any]
                if self._run_files is not None:
                    summary = build_summary(self._run_files)
                else:
                    summary = self._engine.build_summary()
                summary["run_config"] = {
                    "seed": self._seed,
                    "max_turns": self._max_turns,
                    "start_ts_ms": self._start_ts_ms,
                    "ts_step_ms": self._ts_step_ms,
                    "max_trade_exchanges": self._max_trade_exchanges,
                    "max_auction_actions": self._max_auction_actions,
                }
                await summary_handler(summary)
                if self._run_files is not None:
                    write_usage_artifacts(self._run_files)
                    await self._write_pricing_snapshot_artifact()
                    write_experiment_review_artifacts(
                        self._run_files,
                        benchmark_tracks=["long_horizon_game"],
                        models=[player.to_status() for player in self._players],
                        reasoning_policy=self._common_reasoning_policy(),
                        batch_type="full_game_single",
                    )
                    write_scorecard_artifacts(self._run_files)
                    write_replay_verification_artifacts(self._run_files)
                    write_trace_failure_artifacts(self._run_files)
                    self._run_files.write_artifact_manifest()
                    report = json.loads(self._run_files.replay_report_path.read_text(encoding="utf-8"))
                    self._run_files.write_json_artifact(self._run_files.run_dir / "completion.json", {
                        "run_id": self.run_id, "finalized": True, "replay_status": report["status"],
                        "complete": report["status"] == "passed" and not (
                            self._run_files.run_dir / "operator_stop.json").exists(),
                    })
                    if report["status"] != "passed" and self._run_files.events_path.exists():
                        raise RuntimeError("Finalization failed replay verification; run is not complete")
        except Exception as exc:
            if self._run_files is not None:
                self._run_files.write_json_artifact(self._run_files.run_dir / "failure.json", {
                    "run_id": self.run_id, "error": str(exc), "complete": False,
                    "phase": self._engine.state.phase, "turn_index": self._engine.state.turn_index,
                })
                write_usage_artifacts(self._run_files)
            raise
        finally:
            await self._close_openrouter()

    def _common_reasoning_policy(self) -> dict[str, Any] | None:
        policies = [player.reasoning for player in self._players]
        if not policies:
            return None
        first = policies[0]
        return first if all(policy == first for policy in policies) else None

    async def _write_pricing_snapshot_artifact(self) -> None:
        if self._run_files is None:
            return
        if self._stop_reason is not None and self._run_files.pricing_snapshot_path.exists():
            return
        method = getattr(self._openrouter, "get_models", None) if self._stop_reason is None else None
        payload: dict[str, Any]
        if method is None:
            payload = {
                "schema_version": "v1",
                "source": "openrouter_get_models",
                "status": "unavailable",
                "reason": "operator_stop" if self._stop_reason is not None else "client_has_no_get_models",
            }
        else:
            try:
                # Durable clients apply their own recorded metadata deadline.
                timeout = None if getattr(self._openrouter, "durable_call_records", False) is True else 15
                result = await asyncio.wait_for(method(), timeout=timeout)
            except asyncio.TimeoutError:
                self._run_files.write_json_artifact(self._run_files.pricing_snapshot_path, {
                    "status": "error", "reason": "metadata_deadline_exceeded"})
                return
            payload = {
                "schema_version": "v1",
                "source": "openrouter_get_models",
                "status": "ok" if getattr(result, "ok", False) else "error",
                "status_code": getattr(result, "status_code", None),
                "request_id": getattr(result, "request_id", None),
                "error": getattr(result, "error", None),
                "error_type": getattr(result, "error_type", None),
                "data": getattr(result, "response_json", None),
            }
        self._run_files.write_json_artifact(self._run_files.pricing_snapshot_path, payload)

    async def _event_stream(
        self,
        on_decision: DecisionCallback | None = None,
    ) -> AsyncIterable[dict[str, Any]]:
        recovered_start_exists = (
            self._recovered_pending_decision_id is not None
            and self._run_files is not None
            and any(row.get("phase") == "decision_started"
                    and row.get("decision_id") == self._recovered_pending_decision_id
                    for row in iter_jsonl_strict(self._run_files.decisions_path))
        )

        async def write_decision(entry: dict[str, Any]) -> None:
            if (recovered_start_exists and entry.get("phase") == "decision_started"
                    and entry.get("decision_id") == self._recovered_pending_decision_id):
                return
            if on_decision is not None:
                await on_decision(entry)
            elif self._run_files is not None:
                self._run_files.write_decision(entry)

        decisions_this_turn = 0
        last_turn = -1
        while True:
            await self._await_resume()
            async with self._advance_lock:
                if self._stop_reason is not None and not self._engine.is_game_over():
                    if self._run_files is not None:
                        self._run_files.write_json_artifact(self._run_files.run_dir / "operator_stop.json", {
                            "schema_version": "v1", "run_id": self.run_id, "reason": self._stop_reason,
                            "action_count": len(self._applied_decision_ids), "event_count": self._engine.event_count,
                        })
                    self._engine.request_stop(self._stop_reason)
                _, events, decision, _ = self._engine.advance_until_decision(max_steps=1)
            if not events and decision is None:
                break
            for event in events:
                await self._await_resume()
                self._prompt_memory.update(event)
                yield event
            if decision is not None:
                await self._await_resume()
                if self._stop_reason is not None:
                    continue
                if decision["turn_index"] != last_turn:
                    decisions_this_turn = 0
                    last_turn = decision["turn_index"]
                decisions_this_turn += 1
                if decisions_this_turn > MAX_DECISIONS_PER_TURN:
                    raise RuntimeError(f"No-progress guard: more than {MAX_DECISIONS_PER_TURN} decisions in one turn; run is incomplete")
                try:
                    outcome = await self._resolve_decision(decision, write_decision)
                except DecisionStopped:
                    continue
                self._pending_resolution = PendingResolution(decision=decision, outcome=outcome)
                await self._await_resume()
                pending = self._pending_resolution
                self._pending_resolution = None
                if pending is None:
                    continue
                decision = pending.decision
                outcome = self._decision_resolver.ensure_valid_outcome(decision=decision, outcome=pending.outcome)
                async with self._advance_lock:
                    decision_id = decision["decision_id"]
                    if decision_id in self._applied_decision_ids:
                        raise RuntimeError(f"Decision {decision_id} already applied.")
                    _, action_events, _, _ = self._engine.apply_action(
                        outcome.action,
                        decision_meta=outcome.decision_meta,
                    )
                    self._applied_decision_ids.add(decision_id)
                resolved_entry = self.resolved_entry(decision, outcome, action_events)
                if self._run_files is not None:
                    action_entry = self.action_entry(decision, outcome)
                    write_commit(self._run_files, action_entry, resolved_entry, action_events)
                    self._run_files.write_action(action_entry)
                await write_decision(resolved_entry)
                for event in action_events:
                    await self._await_resume()
                    self._prompt_memory.update(event)
                    yield event
                if self._engine.is_game_over():
                    break
                continue
            if self._engine.is_game_over():
                break

    async def _resolve_decision(
        self,
        decision: dict[str, Any],
        log_writer: DecisionCallback | None,
    ) -> DecisionOutcome:
        player_id = decision["player_id"]
        player_config = self._player_configs[player_id]
        baseline_id = self._baseline_strategies.get(player_id)
        if baseline_id is not None:
            sequence_meta = {
                "actor_type": "baseline",
                "baseline_id": baseline_id,
                "prompt_pipeline": {
                    "status": "unchanged",
                    "note": "Baseline actor selected from legal actions without prompt construction or OpenRouter.",
                },
            }
            if log_writer is not None:
                await log_writer(
                    self._decision_resolver.build_decision_log_entry(
                        decision=decision,
                        player_config=player_config,
                        phase="decision_started",
                        action=None,
                        attempts=[],
                        retry_used=False,
                        fallback_used=False,
                        fallback_reason=None,
                        request_start_ms=None,
                        prompt_messages=[],
                        prompt_payload=None,
                        prompt_payload_raw=None,
                        sequence_meta=sequence_meta,
                        automated=True,
                    )
                )
            action = choose_baseline_action(
                decision,
                baseline_id,
                seed_material={
                    "run_id": self.run_id,
                    "seed": self._seed,
                    "turn_index": decision.get("turn_index"),
                    "player_id": player_id,
                },
            )
            return DecisionOutcome(
                action=action,
                decision_meta={"valid": True, "error": None},
                attempts=[],
                retry_used=False,
                fallback_used=False,
                fallback_reason=None,
                sequence_meta=sequence_meta,
                automated=True,
            )
        return await self._decision_resolver.resolve_decision(
            decision=decision,
            player_config=player_config,
            log_writer=log_writer,
            stop_requested=lambda: self._stop_reason is not None,
        )

    def _rules_validator(self, decision: dict[str, Any], action: dict[str, Any]) -> list[str]:
        return self._engine.validate_action_for_decision(action, decision)

    def _write_static_run_artifacts(self) -> None:
        if self._run_files is None:
            return
        players_payload = _players_payload(self._players)
        self._run_files.write_json_artifact(self._run_files.run_dir / "recovery_prompts.json",
                                            {player.player_id: player.system_prompt for player in self._players})
        seat_assignment = _seat_assignment_payload(
            run_id=self.run_id,
            players=self._players,
            mode=str(self._seat_assignment_metadata.get("permutation_mode") or "configured_order"),
            permutation_id=self._seat_assignment_metadata.get("permutation_id"),
            permutation_seed_material=self._seat_assignment_metadata.get("permutation_seed_material"),
            batch_id=self._seat_assignment_metadata.get("batch_id"),
            batch_run_index=self._seat_assignment_metadata.get("batch_run_index"),
        )
        from .response_policy import policy_manifest
        run_config = {
            "schema_version": "v1",
            "run_config_version": "run_config_v1",
            "treatment_version": "audit_corrected_v2",
            "treatment_fingerprint": treatment_fingerprint(),
            "fallback_policy": "finance_before_bankruptcy_v2",
            "infrastructure_policy": "fail_without_action_v2",
            "response_policy": policy_manifest(),
            "run_id": self.run_id,
            "mode": "full_game",
            "seed": self._seed,
            "max_turns": self._max_turns,
            "start_ts_ms": self._start_ts_ms,
            "ts_step_ms": self._ts_step_ms,
            "max_trade_exchanges": self._max_trade_exchanges,
            "max_auction_actions": self._max_auction_actions,
            "engine": {
                "deterministic_rng_seed": self._seed,
                "event_timestamps": {
                    "start_ts_ms": self._start_ts_ms,
                    "ts_step_ms": self._ts_step_ms,
                },
            },
            "players": players_payload["players"],
            "seat_assignment": seat_assignment["assignments"],
            "baseline_strategies": self._baseline_strategies,
            "replay": {
                "enabled_by_default": True,
                "source_actions": "actions.jsonl",
                "canonical_events": "events.jsonl",
            },
            "prompt_pipeline": {
                "status": "versioned_refusal_recovery",
                "note": "Initial and ordinary corrective prompts are unchanged. Explicit Claude refusals can use an action-only retry and a named fallback model.",
            },
        }
        self._run_files.write_run_config(run_config)
        self._run_files.write_players(players_payload)
        self._run_files.write_seat_assignment(seat_assignment)

    @staticmethod
    def action_entry(decision: dict[str, Any], outcome: DecisionOutcome) -> dict[str, Any]:
        return {
            "decision_id": decision["decision_id"],
            "actor_player_id": decision["player_id"],
            "decision_type": decision["decision_type"],
            "turn_index": decision["turn_index"],
            "action": outcome.action,
            "decision_meta": outcome.decision_meta,
        }

    def resolved_entry(
        self,
        decision: dict[str, Any],
        outcome: DecisionOutcome,
        action_events: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return self._decision_resolver.build_decision_log_entry(
            decision=decision,
            player_config=self._player_configs[decision["player_id"]],
            phase="decision_resolved",
            action=outcome.action,
            attempts=outcome.attempts,
            retry_used=outcome.retry_used,
            fallback_used=outcome.fallback_used,
            fallback_reason=outcome.fallback_reason,
            action_events=action_events,
            applied=True,
            sequence_meta=outcome.sequence_meta,
            automated=outcome.automated,
        )

    async def _close_openrouter(self) -> None:
        close = getattr(self._openrouter, "aclose", None)
        if close is None:
            return
        result = close()
        if asyncio.iscoroutine(result):
            await result

    async def _await_resume(self) -> None:
        if self._resume_event.is_set():
            return
        await self._resume_event.wait()


def _players_payload(players: list[PlayerConfig]) -> dict[str, Any]:
    return {
        "schema_version": "v1",
        "players_version": "players_v1",
        "players": [
            {
                "player_id": player.player_id,
                "name": player.name,
                "openrouter_model_id": player.openrouter_model_id,
                "model_display_name": player.model_display_name,
                "reasoning": player.reasoning,
                "provider": player.provider,
                "system_prompt_logged": False,
            }
            for player in players
        ],
    }


def _seat_assignment_payload(
    *,
    run_id: str,
    players: list[PlayerConfig],
    mode: str,
    permutation_id: Any = None,
    permutation_seed_material: Any = None,
    batch_id: Any = None,
    batch_run_index: Any = None,
) -> dict[str, Any]:
    assignments = [
        {
            "player_id": player.player_id,
            "player_name": player.name,
            "openrouter_model_id": player.openrouter_model_id,
            "model_display_name": player.model_display_name,
            "seat_index": index,
            "turn_order": index,
        }
        for index, player in enumerate(players)
    ]
    digest_payload = {
        "assignments": assignments,
        "mode": mode,
        "permutation_id": permutation_id,
        "permutation_seed_material": permutation_seed_material,
    }
    digest_source = json.dumps(digest_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    payload: dict[str, Any] = {
        "schema_version": "v1",
        "seat_assignment_version": "seat_assignment_v1",
        "run_id": run_id,
        "permutation_mode": mode,
        "permutation_id": str(permutation_id or f"{mode}:0"),
        "permutation_seed_material": permutation_seed_material,
        "permutation_digest": hashlib.sha1(digest_source.encode("utf-8")).hexdigest(),
        "assignments": assignments,
    }
    if batch_id is not None:
        payload["batch_id"] = str(batch_id)
    if batch_run_index is not None:
        payload["batch_run_index"] = int(batch_run_index)
    return payload
