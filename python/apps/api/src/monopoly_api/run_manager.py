from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from pathlib import Path
from typing import Any, Callable

from fastapi import WebSocket

from monopoly_telemetry import (
    RunFiles,
    build_run_files,
    init_run_files,
)

from monopoly_telemetry.run_files import read_json_object as _read_json
from monopoly_api.saved_runs import SavedRuns
from monopoly_api.mock_runner import build_idle_snapshot
from monopoly_arena import LlmRunner, OpenRouterClient, PlayerConfig
from monopoly_arena.player_config import DEFAULT_SYSTEM_PROMPT, EXPECTED_PLAYER_COUNT, derive_model_display_name
from monopoly_arena.treatment import treatment_fingerprint
from monopoly_api.ws_protocol import make_event, make_hello, make_snapshot
from monopoly_api.decision_index import DecisionIndex


class RunManager:
    def __init__(
        self,
        runs_dir: Path,
        *,
        runner_factory: Callable[..., LlmRunner] | None = None,
        openrouter_factory: Callable[[], OpenRouterClient] | None = None,
    ) -> None:
        self.saved = SavedRuns(runs_dir)
        self._clients: set[WebSocket] = set()
        self._runner: LlmRunner | None = None
        self._runner_task: asyncio.Task[None] | None = None
        self._run_id: str | None = None
        self._snapshot: dict[str, Any] | None = None
        self._seq: int | None = None
        self._turn_index: int | None = None
        self._telemetry: RunFiles | None = None
        self._players: list[PlayerConfig] = []
        self._decision_index: DecisionIndex | None = None
        self._paused = False
        self._lock = asyncio.Lock()
        self._runner_factory = runner_factory or LlmRunner
        self._openrouter_factory = openrouter_factory or OpenRouterClient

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
            if len(players) != EXPECTED_PLAYER_COUNT:
                raise ValueError(f"Exactly {EXPECTED_PLAYER_COUNT} players are required for LLM runs.")
            run_id = self._generate_run_id(
                seed,
                players,
                max_turns=max_turns,
                max_trade_exchanges=max_trade_exchanges,
                max_auction_actions=max_auction_actions,
            )
            if self._is_running() and self._run_id == run_id:
                return run_id
            existing = build_run_files(self.saved.root, run_id)
            if existing.events_path.exists() or existing.run_config_path.exists():
                raise ValueError("Run already exists; use recovery or a distinct run id")
            if self._runner_task is not None and self._runner_task.done():
                self._runner_task = None
            if self._is_running():
                await self._stop_run_locked()
            self._run_id = run_id
            self._telemetry = init_run_files(self.saved.root, run_id)
            self._decision_index = DecisionIndex(self._telemetry, entries=())
            self._players = players
            self._runner = self._runner_factory(
                seed=seed,
                players=players,
                run_id=run_id,
                openrouter=self._openrouter_factory(),
                run_files=self._telemetry,
                max_turns=max_turns,
                max_trade_exchanges=max_trade_exchanges,
                max_auction_actions=max_auction_actions,
            )
            self._paused = False
            self._snapshot = self._runner.get_snapshot()
            self._turn_index = self._snapshot["turn_index"]
            self._seq = None
            await self.broadcast_snapshot(self._snapshot)
            self._runner_task = asyncio.create_task(self._run_loop(run_id))
            return run_id

    async def stop_run(self) -> None:
        async with self._lock:
            await self._stop_run_locked()

    async def recover_run(self, run_id: str) -> str:
        async with self._lock:
            if self._is_running():
                if self._run_id == run_id:
                    return run_id
                raise ValueError("Another run is currently active.")
            run_files = self.saved.files(run_id)
            if run_files is None:
                raise FileNotFoundError(f"Run '{run_id}' was not found.")
            if (run_files.run_dir / "operator_stop.json").exists():
                raise ValueError("An operator-stopped game cannot be resumed.")
            if (run_files.run_dir / "completion.json").exists() and _read_json(run_files.run_dir / "completion.json").get("complete"):
                raise ValueError("Completed runs cannot be recovered as interrupted runs.")

            run_config = _read_json(run_files.run_config_path)
            # Historical runs have no fingerprint; recovering them would rewrite their evidence.
            if run_config.get("treatment_fingerprint") != treatment_fingerprint():
                raise ValueError("Cannot resume under a different executable treatment")
            if run_config.get("run_id") != run_id:
                raise ValueError("Run configuration does not match the requested run id.")
            from monopoly_telemetry.commit import repair_committed_tails
            repair_committed_tails(run_files)
            from monopoly_engine.replay import load_jsonl
            events = load_jsonl(run_files.events_path)
            actions = load_jsonl(run_files.actions_path)
            decisions = load_jsonl(run_files.decisions_path)
            recovery_prompts = _read_json(run_files.run_dir / "recovery_prompts.json")
            for entry in run_config.get("players", []):
                if entry.get("player_id") in recovery_prompts:
                    entry["system_prompt"] = recovery_prompts[entry["player_id"]]
            if not events:
                raise ValueError("Interrupted run has no recorded events.")
            players = _recovery_player_configs(run_config, decisions)

            self._run_id = run_id
            self._telemetry = init_run_files(self.saved.root, run_id)
            self._decision_index = DecisionIndex(self._telemetry, entries=decisions)
            self._players = players
            self._runner = self._runner_factory(
                seed=int(run_config["seed"]),
                players=players,
                run_id=run_id,
                openrouter=self._openrouter_factory(),
                run_files=self._telemetry,
                max_turns=int(run_config.get("max_turns", 200)),
                start_ts_ms=int(run_config.get("start_ts_ms", 0)),
                ts_step_ms=int(run_config.get("ts_step_ms", 250)),
                max_trade_exchanges=int(run_config.get("max_trade_exchanges", 20)),
                max_auction_actions=int(run_config.get("max_auction_actions", 200)),
                baseline_strategies=_dict(run_config.get("baseline_strategies")),
                resume_actions=actions,
                resume_events=events,
            )
            self._paused = False
            self._snapshot = self._runner.get_snapshot()
            self._turn_index = self._snapshot.get("turn_index")
            self._seq = events[-1].get("seq")
            await self.broadcast_snapshot(self._snapshot)
            self._runner_task = asyncio.create_task(self._run_loop(run_id))
            return run_id

    def get_status(self) -> dict[str, Any]:
        running = self._is_running()
        return {
            "running": running,
            "paused": self._paused,
            "run_id": self._run_id,
            "turn_index": self._turn_index,
            "connected_clients": len(self._clients),
            "players": [player.to_status() for player in self._players],
        }

    def get_snapshot(self) -> dict[str, Any]:
        if self._snapshot is None:
            return build_idle_snapshot()
        return copy.deepcopy(self._snapshot)

    async def subscribe(self, websocket: WebSocket) -> None:
        self._clients.add(websocket)
        try:
            await websocket.send_json(make_hello(self._run_id))
            await websocket.send_json(make_snapshot(self.get_snapshot()))
        except Exception:
            self._clients.discard(websocket)

    async def unsubscribe(self, websocket: WebSocket) -> None:
        self._clients.discard(websocket)

    async def broadcast_event(self, event: dict[str, Any]) -> None:
        self._seq = event.get("seq")
        self._turn_index = event.get("turn_index")
        if self._telemetry is not None:
            self._telemetry.write_event(event)
        await self._broadcast(make_event(event))

    async def broadcast_snapshot(self, snapshot: dict[str, Any]) -> None:
        self._snapshot = snapshot
        self._turn_index = snapshot.get("turn_index")
        if self._telemetry is not None:
            self._telemetry.write_snapshot(snapshot)
        await self._broadcast(make_snapshot(snapshot))

    async def _run_loop(self, run_id: str) -> None:
        runner = self._runner
        if runner is None or self._run_id != run_id:
            return
        await runner.run(
            on_event=self.broadcast_event,
            on_snapshot=self.broadcast_snapshot,
            on_summary=self._write_summary,
            on_decision=self._record_decision,
        )

    async def _write_summary(self, summary: dict[str, Any]) -> None:
        if self._telemetry is not None:
            self._telemetry.write_summary(summary)

    async def _broadcast(self, message: dict[str, Any]) -> None:
        if not self._clients:
            return
        clients = list(self._clients)
        results = await asyncio.gather(
            *(self._safe_send(client, message) for client in clients),
            return_exceptions=True,
        )
        for client, result in zip(clients, results):
            if isinstance(result, Exception):
                self._clients.discard(client)

    async def _safe_send(self, websocket: WebSocket, message: dict[str, Any]) -> None:
        await websocket.send_json(message)

    async def _stop_run_locked(self) -> None:
        if self._runner_task is None:
            return
        if self._runner is not None:
            self._runner.request_stop("STOPPED")
            self._runner.resume()
        task = self._runner_task
        if task is not None and not task.done():
            task.cancel()
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._runner_task = None
        self._runner = None
        self._paused = False

    @staticmethod
    def _generate_run_id(
        seed: int,
        players: list[PlayerConfig],
        *,
        max_turns: int,
        max_trade_exchanges: int,
        max_auction_actions: int,
    ) -> str:
        players_blob = [
            {
                "player_id": player.player_id,
                "name": player.name,
                "openrouter_model_id": player.openrouter_model_id,
                "system_prompt": player.system_prompt,
                "provider": player.provider,
                "reasoning": player.reasoning,
            }
            for player in players
        ]
        seed_blob = json.dumps(
            {
                "seed": seed,
                "treatment_fingerprint": treatment_fingerprint(),
                "players": players_blob,
                "max_turns": max_turns,
                "max_trade_exchanges": max_trade_exchanges,
                "max_auction_actions": max_auction_actions,
            },
            sort_keys=True,
        )
        digest = hashlib.sha1(seed_blob.encode("utf-8")).hexdigest()[:8]
        return f"mock-{seed}-{digest}"

    async def _record_decision(self, entry: dict[str, Any]) -> None:
        if self._telemetry is not None:
            self._telemetry.write_decision(entry)
        if self._decision_index is not None:
            self._decision_index.record_entry(entry)

    async def pause(self) -> None:
        async with self._lock:
            if self._runner is None or not self._is_running() or self._paused:
                return
            self._paused = True
            self._runner.pause()

    async def resume(self) -> None:
        async with self._lock:
            if self._runner is None or not self._is_running():
                self._paused = False
                return
            if not self._paused:
                return
            self._paused = False
            self._runner.resume()

    def get_recent_decisions(self, limit: int) -> list[dict[str, Any]]:
        if self._decision_index is None:
            return []
        return self._decision_index.recent(limit=limit)

    def get_decision_bundle(self, decision_id: str) -> dict[str, Any] | None:
        if self._decision_index is None:
            return None
        return self._decision_index.get_bundle(decision_id)

    def get_decisions_for_run(
        self, run_id: str, limit: int | None = None, *, offset: int = 0,
    ) -> list[dict[str, Any]] | None:
        run_files = self.saved.files(run_id)
        if run_files is None:
            return None
        index = self._resolve_decision_index(run_id, run_files)
        return index.ordered(limit=limit, offset=offset)

    def get_decision_bundle_for_run(self, run_id: str, decision_id: str) -> dict[str, Any] | None:
        run_files = self.saved.files(run_id)
        if run_files is None:
            return None
        index = self._resolve_decision_index(run_id, run_files)
        return index.get_bundle(decision_id)

    def _is_running(self) -> bool:
        return self._runner_task is not None and not self._runner_task.done()

    def _resolve_decision_index(self, run_id: str, run_files: RunFiles) -> DecisionIndex:
        if self._decision_index is not None and self._run_id == run_id:
            return self._decision_index
        return DecisionIndex.saved(run_files)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _recovery_player_configs(
    run_config: dict[str, Any],
    decisions: list[dict[str, Any]],
) -> list[PlayerConfig]:
    entries = [entry for entry in _list(run_config.get("players")) if isinstance(entry, dict)]
    if len(entries) != EXPECTED_PLAYER_COUNT:
        raise ValueError(f"Interrupted run must contain exactly {EXPECTED_PLAYER_COUNT} player configurations.")

    prompts_by_player: dict[str, set[str]] = {}
    for decision in decisions:
        player_id = decision.get("player_id")
        if not isinstance(player_id, str):
            continue
        for message in _list(decision.get("prompt_messages")):
            if not isinstance(message, dict) or message.get("role") != "system":
                continue
            content = message.get("content")
            if isinstance(content, str) and content:
                prompts_by_player.setdefault(player_id, set()).add(content)

    baseline_players = set(_dict(run_config.get("baseline_strategies")))
    players: list[PlayerConfig] = []
    for entry in entries:
        player_id = entry.get("player_id")
        model_id = entry.get("openrouter_model_id")
        if not isinstance(player_id, str) or not player_id:
            raise ValueError("Interrupted run contains a player without a valid player_id.")
        if not isinstance(model_id, str) or not model_id:
            raise ValueError(f"Interrupted run player '{player_id}' has no model id.")
        observed_prompts = prompts_by_player.get(player_id, set())
        if len(observed_prompts) > 1:
            raise ValueError(f"Interrupted run player '{player_id}' used multiple system prompts.")
        if observed_prompts:
            system_prompt = next(iter(observed_prompts))
        elif isinstance(entry.get("system_prompt"), str) and entry["system_prompt"]:
            system_prompt = entry["system_prompt"]
        elif player_id in baseline_players:
            system_prompt = DEFAULT_SYSTEM_PROMPT
        else:
            raise ValueError(f"Interrupted run player '{player_id}' has no recoverable system prompt.")
        players.append(
            PlayerConfig(
                player_id=player_id,
                name=str(entry.get("name") or player_id),
                openrouter_model_id=model_id,
                model_display_name=str(entry.get("model_display_name") or derive_model_display_name(model_id)),
                system_prompt=system_prompt,
                reasoning=entry.get("reasoning") if isinstance(entry.get("reasoning"), dict) else None,
                provider=entry.get("provider") if isinstance(entry.get("provider"), dict) else None,
            )
        )
    return players
