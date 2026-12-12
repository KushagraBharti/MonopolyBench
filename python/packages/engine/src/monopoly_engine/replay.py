from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Iterable, Iterator

from .engine import Engine

UNCAPPED_MAX_AUTO_STEPS = 10_000


def _finite_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("Non-finite replay value")
    return value


_decoder = json.JSONDecoder(parse_float=_finite_float, parse_constant=_finite_float)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return list(iter_jsonl(path))


def iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    """Validate each replay record without retaining earlier rows in memory."""
    if not path.exists():
        return
    with path.open("rb") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                parsed = _decoder.decode(line.decode("utf-8"))
            except (ValueError, RecursionError) as exc:
                raise ValueError(f"{path.name}:{line_number}: invalid JSON") from exc
            if not isinstance(parsed, dict):
                raise ValueError(f"{path.name}:{line_number}: expected an object")
            yield parsed


def replay_actions(
    *,
    seed: int,
    players: list[dict[str, Any]],
    run_id: str,
    actions: Iterable[dict[str, Any]],
    max_turns: int | None = 200,
    start_ts_ms: int = 0,
    ts_step_ms: int = 250,
    max_trade_exchanges: int = 20,
    max_auction_actions: int = 200,
    assert_decision_ids: bool = True,
    operator_stop: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    engine = Engine(
        seed=seed,
        players=players,
        run_id=run_id,
        max_turns=max_turns,
        start_ts_ms=start_ts_ms,
        ts_step_ms=ts_step_ms,
        max_trade_exchanges=max_trade_exchanges,
        max_auction_actions=max_auction_actions,
    )
    return replay_into(engine, actions, assert_decision_ids=assert_decision_ids, operator_stop=operator_stop)


def _step_limit(engine: Engine) -> int:
    if engine._max_turns is None:
        return UNCAPPED_MAX_AUTO_STEPS
    return max(1, engine._max_turns + len(engine.state.players) + 1)


def _apply_recorded_actions(
    engine: Engine,
    actions: Iterable[dict[str, Any]],
    assert_decision_ids: bool,
) -> list[dict[str, Any]]:
    """Stop immediately after the last action. Its events can include the next menu."""
    events: list[dict[str, Any]] = []
    max_auto_steps = _step_limit(engine)
    for entry in actions:
        decision = engine._advance(events, max_auto_steps)
        if decision is None:
            if engine.is_game_over():
                raise ValueError("Extra action after terminal game state.")
            raise ValueError("Replay could not reach the next decision before applying an action.")
        if assert_decision_ids:
            expected_id = entry.get("decision_id")
            if isinstance(expected_id, str) and decision.get("decision_id") != expected_id:
                raise ValueError("Decision id mismatch during replay.")
        action_payload = entry.get("action") if isinstance(entry.get("action"), dict) else entry
        if not isinstance(action_payload, dict):
            raise ValueError("Invalid action payload for replay.")
        decision_meta = entry.get("decision_meta") if isinstance(entry.get("decision_meta"), dict) else None
        engine._apply_action(action_payload, events, decision_meta=decision_meta)
    return events


def replay_into(
    engine: Engine,
    actions: Iterable[dict[str, Any]],
    *,
    assert_decision_ids: bool = True,
    operator_stop: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Replay on a fresh engine so callers can inspect its final state without a second pass."""
    events = _apply_recorded_actions(engine, actions, assert_decision_ids)

    if operator_stop is not None:
        fields = {"schema_version", "run_id", "action_count", "event_count", "reason"}
        if not isinstance(operator_stop, dict) or operator_stop.keys() != fields:
            raise ValueError("Invalid operator stop fields.")
        event_count = operator_stop["event_count"]
        reason = operator_stop["reason"]
        if (operator_stop["schema_version"] != "v1" or operator_stop["run_id"] != engine.run_id
                or type(operator_stop["action_count"]) is not int or operator_stop["action_count"] != engine.action_count
                or type(event_count) is not int or event_count < 0
                or not isinstance(reason, str) or not reason.strip() or reason in {"TURN_LIMIT", "BANKRUPTCY"}):
            raise ValueError("Invalid operator stop metadata.")
        # An operator can stop after an automatic turn or at the next menu.
        # Reach the recorded boundary without crossing an unanswered decision.
        while len(events) < event_count and not engine.is_game_over():
            if engine._advance(events, 1) is not None:
                break
        if engine.is_game_over() or len(events) != event_count:
            raise ValueError("Operator stop does not match a live engine boundary.")
        engine.request_stop(reason)
    if not engine.is_game_over():
        engine._advance(events, _step_limit(engine))

    return events


_canonical = json.JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode


def canonical_event_lines(events: Iterable[dict[str, Any]]) -> list[str]:
    return [_canonical(event) for event in events]


def replay_interrupted(
    engine: Engine, actions: list[dict[str, Any]], recorded: list[dict[str, Any]], *, step_boundary: bool,
) -> tuple[list[dict[str, Any]], str | None]:
    """Restore a fresh engine and return its events and any unanswered decision ID."""
    if any(not isinstance(entry.get("action"), dict) for entry in actions):
        raise ValueError("Interrupted-run replay found an invalid recorded action.")
    events = _apply_recorded_actions(engine, actions, True)
    if step_boundary:
        # Cloud commits one automatic step at a time.
        while len(events) < len(recorded) and not engine.is_game_over():
            before = len(events)
            if engine._advance(events, 1) is not None or len(events) == before:
                break
    elif len(events) < len(recorded) and not engine.is_game_over():
        # Local journals can stop at the last action or at the following menu.
        engine._advance(events, _step_limit(engine))
        if engine._pending_decision is None and not engine.is_game_over():
            raise ValueError("Interrupted run has no recoverable pending decision.")

    # Compare once, with the same number and boolean semantics as full verification.
    index = next((i for i, (actual, expected) in enumerate(zip(events, recorded))
                  if _canonical(actual) != _canonical(expected)), min(len(events), len(recorded)))
    if index != len(events) or index != len(recorded):
        raise ValueError(f"Interrupted-run event replay mismatch at index {index} "
                         f"(replayed={len(events)}, recorded={len(recorded)}).")
    pending_id = str(engine._pending_decision["decision_id"]) if engine._pending_decision else None
    return events, pending_id
