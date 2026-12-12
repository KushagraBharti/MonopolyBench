"""Own one local game. Saved reports and cloud jobs have independent lifecycles."""
from __future__ import annotations

import asyncio
import copy
from contextlib import ExitStack
import json
from pathlib import Path
import re
from typing import Any, Callable

from fastapi import WebSocket

from monopoly_arena import LlmRunner, OpenRouterClient, PlayerConfig
from monopoly_arena.ownership import claim_output
from monopoly_arena.paths import artifact_id
from monopoly_arena.player_config import DEFAULT_SYSTEM_PROMPT, derive_model_display_name, validate_player_entries
from monopoly_arena.treatment import local_run_id, treatment_fingerprint
from monopoly_engine import create_initial_state
from monopoly_telemetry import RunFiles, build_run_files
from monopoly_telemetry.commit import Recovery, prepare_recovery

from .decision_index import DecisionIndex, Stamp, file_stamp
from .saved_runs import SavedRuns
from .ws_protocol import LiveFeed


class RunManager:
    def __init__(self, runs_dir: Path, *, openrouter_factory: Callable[[], OpenRouterClient] = OpenRouterClient) -> None:
        self.saved = SavedRuns(runs_dir)
        self._openrouter_factory = openrouter_factory
        self._lock = asyncio.Lock()
        self._feed = LiveFeed(self.get_status)
        self._runner: LlmRunner | None = None
        self._runner_task: asyncio.Task[None] | None = None
        self._run_id: str | None = None
        self._snapshot: dict[str, Any] | None = None
        self._turn_index: int | None = None
        self._players: list[dict[str, Any]] = []
        self._decision_index: DecisionIndex | None = None
        self._finished_stamp: Stamp = None
        self._error: str | None = None
        self._stopped = False

    async def start_run(
        self,
        seed: int,
        players: list[PlayerConfig],
        *,
        max_turns: int = 200,
        max_trade_exchanges: int = 20,
        max_auction_actions: int = 200,
    ) -> str:
        async with self._lock:
            validate_player_entries([p.to_status() for p in players], source="Run")
            settings = dict(max_turns=max_turns, max_trade_exchanges=max_trade_exchanges,
                            max_auction_actions=max_auction_actions)
            run_id = local_run_id("mock", seed, players, **settings)
            if self._runner and self._run_id == run_id:
                return run_id
            files = build_run_files(self.saved.root, run_id)
            with ExitStack() as owner:
                owner.enter_context(claim_output(files.run_dir, new_run=True))
                await self._stop_run_locked()
                return await self._launch(owner, files, players, DecisionIndex(files, entries=()),
                                          None, seed=seed, **settings)

    async def recover_run(self, run_id: str) -> str:
        async with self._lock:
            if self._runner:
                if self._run_id == run_id:
                    return run_id
                raise ValueError("Another run is currently active.")
            files = self.saved.files(run_id)
            if files is None:
                raise FileNotFoundError(f"Run '{run_id}' was not found.")
            if files.run_id != run_id:
                raise ValueError("An exported game must be recovered from its original run directory.")
            with ExitStack() as owner:
                owner.enter_context(claim_output(files.run_dir))
                return await self._recover(owner, files)

    async def _recover(self, owner: ExitStack, files: RunFiles) -> str:
        run_id = files.run_id
        if (files.run_dir / ".writer.lock").exists():
            raise ValueError("Cloud jobs must be recovered from the dashboard.")
        if (files.run_dir / "operator_stop.json").exists():
            raise ValueError("An operator-stopped game cannot be resumed.")
        if _metadata(files.run_dir / "completion.json").get("complete"):
            raise ValueError("Completed runs cannot be recovered as interrupted runs.")

        # Prevent the parent launcher from counting a failure while recovery
        # is still spending against the same batch or campaign.
        batch_id = _metadata(files.seat_assignment_path).get("batch_id")
        if batch_id is not None:
            for folder in ("batches", "campaigns"):
                parent = self.saved.root / folder / artifact_id(batch_id)
                if parent.is_dir():
                    owner.enter_context(claim_output(parent))

        config = _metadata(files.run_config_path)
        if config.get("treatment_fingerprint") != treatment_fingerprint():
            raise ValueError("Cannot resume under a different executable treatment")
        if config.get("run_id") != run_id:
            raise ValueError("Run configuration does not match the requested run id.")
        settings = _recovery_settings(config)
        index = DecisionIndex(files, entries=())
        players, plan = await asyncio.to_thread(_prepare, files, config, index)
        if re.fullmatch(r"mock--?[0-9]+-[0-9a-f]{8}", run_id) and run_id != local_run_id(
            "mock", settings["seed"], players, max_turns=settings["max_turns"],
            max_trade_exchanges=settings["max_trade_exchanges"],
            max_auction_actions=settings["max_auction_actions"],
        ):
            raise ValueError("The recorded settings and prompts do not match the local run id.")
        return await self._launch(owner, files, players, index, plan, **settings)

    async def _launch(
        self, owner: ExitStack, files: RunFiles, players: list[PlayerConfig], index: DecisionIndex,
        plan: Recovery | None, **settings: Any,
    ) -> str:
        client = self._openrouter_factory()
        try:
            runner = LlmRunner(
                run_id=files.run_id, players=players, openrouter=client, run_files=files, event_delay_s=0,
                resume_actions=plan.actions if plan else None, resume_events=plan.events if plan else None,
                resume_started=plan.pending_started if plan else None,
                **settings,
            )
            # Replay must agree before publishing repaired bytes or replacing the
            # last game on screen. From task creation onward the runner owns close.
            snapshot = runner.get_snapshot()
            if plan:
                if not plan.events and not files.snapshot_exists(snapshot):
                    raise ValueError("Missing or conflicting initial checkpoint.")
                plan.apply()
            if not files.snapshot_exists(snapshot):
                files.write_snapshot(snapshot)
        except Exception:
            await client.aclose()
            raise

        self._run_id = files.run_id
        self._players = [p.to_status() for p in players]
        self._error = None
        self._stopped = False
        self._runner = runner
        self._decision_index = index
        self._snapshot = snapshot
        self._turn_index = snapshot["turn_index"]
        self._runner_task = asyncio.create_task(self._run_loop(runner, files, index))
        lease = owner.pop_all()

        def finished(task: asyncio.Task[None]) -> None:
            lease.close()
            if task.cancelled() and self._runner is runner:
                # Cancelled before entering the run loop and its cleanup.
                self._runner = None
                asyncio.create_task(client.aclose())
                self._feed.status_changed()

        self._runner_task.add_done_callback(finished)
        self._feed.publish("SNAPSHOT", snapshot)
        self._feed.status_changed()
        return files.run_id

    async def _run_loop(self, runner: LlmRunner, files: RunFiles, index: DecisionIndex) -> None:
        async def event(row: dict[str, Any]) -> None:
            files.write_event(row)
            self._turn_index = row["turn_index"]
            self._feed.publish("EVENT", row)

        async def snapshot(row: dict[str, Any]) -> None:
            files.write_snapshot(row)
            self._snapshot = row
            self._turn_index = row["turn_index"]
            self._feed.publish("SNAPSHOT", row)
            if self._feed.count:
                # Let the reader display a completed transition before the next
                # model call or synchronous end-of-game report generation.
                await asyncio.sleep(0)

        async def decision(row: dict[str, Any]) -> None:
            files.write_decision(row)
            index.record_entry(row)

        try:
            await runner.run(on_event=event, on_snapshot=snapshot, on_decision=decision)
            self._stopped = (files.run_dir / "operator_stop.json").exists()
        except Exception:
            # LlmRunner records the detailed failure locally. Provider responses,
            # prompts and paths must not be broadcast to every spectator.
            self._error = "Run interrupted. Check the saved run before recovering."
        finally:
            # Keep the already-built index for the finished game until its ledger changes.
            try:
                self._finished_stamp = file_stamp(files.decisions_path)
            except OSError:
                self._finished_stamp = None
            self._runner = None
            self._feed.status_changed()

    async def _stop_run_locked(self) -> None:
        if self._runner and self._runner_task:
            self._runner.request_stop()
            # An HTTP disconnect must not cancel a paid call or interrupt its commit.
            await asyncio.shield(self._runner_task)

    async def stop_run(self) -> None:
        async with self._lock:
            await self._stop_run_locked()

    async def pause(self) -> None:
        async with self._lock:
            if self._runner and not self._runner.is_paused():
                self._runner.pause()
                self._feed.status_changed()

    async def resume(self) -> None:
        async with self._lock:
            if self._runner and self._runner.is_paused():
                self._runner.resume()
                self._feed.status_changed()

    def get_status(self) -> dict[str, Any]:
        return {
            "running": self._runner is not None,
            "paused": self._runner.is_paused() if self._runner else False,
            "run_id": self._run_id,
            "turn_index": self._turn_index,
            "connected_clients": self._feed.count,
            "players": self._players,
            **({"error": self._error} if self._error else {}),
            **({"stopped": True} if self._stopped else {}),
        }

    def get_snapshot(self) -> dict[str, Any]:
        if self._snapshot is not None:
            return copy.deepcopy(self._snapshot)
        idle = create_initial_state("idle", 0, [{"player_id": "idle", "name": "Waiting"}]).to_snapshot()
        return {**idle, "phase": "GAME_OVER", "active_player_id": "idle"}

    async def subscribe(self, websocket: WebSocket, *, status: bool = False) -> None:
        await self._feed.subscribe(websocket, self.get_snapshot(), status=status)

    def get_recent_decisions(self, limit: int) -> list[dict[str, Any]]:
        index = self._resolve_decision_index(self._run_id)
        return index.recent(limit=limit) if index else []

    def get_decision_bundle(self, decision_id: str) -> dict[str, Any] | None:
        index = self._resolve_decision_index(self._run_id)
        return index.get_bundle(decision_id) if index else None

    def get_decisions_for_run(
        self, run_id: str, limit: int | None = None, *, offset: int = 0,
    ) -> list[dict[str, Any]] | None:
        index = self._resolve_decision_index(run_id)
        return index.ordered(limit=limit, offset=offset) if index else None

    def get_decision_bundle_for_run(self, run_id: str, decision_id: str) -> dict[str, Any] | None:
        index = self._resolve_decision_index(run_id)
        return index.get_bundle(decision_id) if index else None

    def _resolve_decision_index(self, run_id: str | None) -> DecisionIndex | None:
        files = self.saved.files(run_id) if run_id else None
        if files is None:
            return None
        index = self._decision_index
        if index is not None and self._run_id == run_id:
            if self._runner is not None or (
                self._finished_stamp is not None and self._finished_stamp == file_stamp(files.decisions_path)
            ):
                return index
        return DecisionIndex.saved(files)


def _metadata(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError(f"Invalid {path.name}")
    return data


def _recovery_settings(config: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for name, default in (("seed", None), ("max_turns", 200), ("max_trade_exchanges", 20),
                          ("max_auction_actions", 200), ("start_ts_ms", 0), ("ts_step_ms", 250)):
        value = config.get(name, default)
        if not (name == "max_turns" and value is None):
            if type(value) is not int or (name.startswith("max_") and value < 1):
                raise ValueError(f"Invalid {name} in interrupted run.")
        values[name] = value
    strategies = config.get("baseline_strategies", {})
    if not isinstance(strategies, dict) or not all(isinstance(v, str) for v in strategies.values()):
        raise ValueError("Invalid baseline strategies in interrupted run.")
    return {**values, "baseline_strategies": strategies}


def _prepare(
    files: RunFiles, config: dict[str, Any], index: DecisionIndex,
) -> tuple[list[PlayerConfig], Recovery]:
    entries = config.get("players")
    if not isinstance(entries, list) or not all(isinstance(row, dict) for row in entries):
        raise ValueError("Invalid player configurations in interrupted run.")
    validate_player_entries(entries, source="Interrupted run")
    prompts = _metadata(files.run_dir / "recovery_prompts.json")

    def prompt(player_id: str, value: Any) -> None:
        if not isinstance(value, str) or not value.strip() or prompts.setdefault(player_id, value) != value:
            raise ValueError(f"Interrupted run player '{player_id}' has inconsistent system prompts.")

    def observe(row: dict[str, Any]) -> None:
        index.record_entry(row)
        for message in row.get("prompt_messages") or ():
            if isinstance(message, dict) and message.get("role") == "system":
                prompt(row["player_id"], message.get("content"))

    plan = prepare_recovery(files, observe)
    if not plan.events:
        # Pricing awaits the network after the initial checkpoint. Never restart
        # a game with missing history if there is evidence of later work.
        initial = {"run_config.json", "recovery_prompts.json", "players.json", "seat_assignment.json",
                   "state", "pricing_snapshot.json", "launch_pricing_snapshot.json"}
        if (any(path.name not in initial for path in files.run_dir.iterdir())
                or any(path.name != "turn_0000.json" for path in files.snapshots_dir.glob("*"))):
            raise ValueError("Interrupted run has no recorded events but contains later artifacts.")
    players = []
    for entry in entries:
        pid = entry["player_id"]
        model = entry.get("openrouter_model_id")
        if not model:
            raise ValueError(f"Interrupted run player '{pid}' has no model id.")
        if "system_prompt" in entry:
            prompt(pid, entry["system_prompt"])
        if pid in config.get("baseline_strategies", {}):
            prompts.setdefault(pid, DEFAULT_SYSTEM_PROMPT)
        if pid not in prompts:
            raise ValueError(f"Interrupted run player '{pid}' has no recoverable system prompt.")
        prompt(pid, prompts[pid])
        players.append(PlayerConfig(
            player_id=pid, name=entry.get("name") or pid, openrouter_model_id=model,
            model_display_name=entry.get("model_display_name") or derive_model_display_name(model),
            system_prompt=prompts[pid], reasoning=entry.get("reasoning"), provider=entry.get("provider"),
        ))
    return players, plan
