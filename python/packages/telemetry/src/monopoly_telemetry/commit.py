"""Durable action commits and conservative repair of interrupted append tails."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
from typing import Any

from .run_files import RunFiles, evidence_paths
from .writer_jsonl import decode_json, append_jsonl, iter_jsonl_strict


def write_commit(files: RunFiles, action: dict[str, Any], decision: dict[str, Any],
                 events: list[dict[str, Any]]) -> None:
    key = hashlib.sha256(action["decision_id"].encode()).hexdigest()
    path = files.run_dir / "commits" / f"{key}.json"
    record = {"action": action, "decision": decision, "events": events}
    if path.exists() and decode_json(path.read_bytes()) != record:
        raise ValueError("Conflicting durable action commit")
    files.write_json_artifact(path, record)


@dataclass
class Recovery:
    """Replay these rows before applying any repair to the interrupted run."""
    actions: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    repairs: list[tuple[Path, dict[str, Any]]] = field(default_factory=list)
    pending_started: bool = False

    def apply(self) -> None:
        for path, row in self.repairs:
            append_jsonl(path, row)


def validate_decisions(
    requests: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    rows: Iterable[dict[str, Any]],
) -> None:
    """Reconcile menus, starts and resolutions in order, including an optional last pending menu."""
    if len(requests) - len(actions) not in (0, 1):
        raise ValueError("Decision request/action count mismatch")
    records = iter(rows)
    for index, event in enumerate(requests):
        payload = event["payload"]
        identity = {
            "run_id": event["run_id"], "turn_index": event["turn_index"],
            "decision_id": payload["decision_id"], "decision_type": payload["decision_type"],
            "player_id": payload["player_id"],
        }
        pending = index == len(actions)
        start = next(records, None)
        if pending and start is None:
            return  # Interrupted or stopped before the model request started.
        if (start is None or start.get("phase") != "decision_started"
                or type(start.get("turn_index")) is not int or not identity.items() <= start.items()):
            raise ValueError(f"decisions.jsonl: decision_started mismatch for {identity['decision_id']}")
        if pending:
            break
        action = actions[index]
        if (action.get("decision_id") != identity["decision_id"]
                or action.get("actor_player_id") != identity["player_id"]
                or action.get("decision_type") != identity["decision_type"]
                or type(action.get("turn_index")) is not int or action["turn_index"] != identity["turn_index"]):
            raise ValueError(f"actions.jsonl: decision identity mismatch for {identity['decision_id']}")
        resolved = next(records, None)
        if (resolved is None or resolved.get("phase") != "decision_resolved"
                or type(resolved.get("turn_index")) is not int or not identity.items() <= resolved.items()):
            raise ValueError(f"decisions.jsonl: decision_resolved mismatch for {identity['decision_id']}")
        if resolved.get("final_action") != action.get("action"):
            raise ValueError("Resolved decision/action payload mismatch")
    if next(records, None) is not None:
        raise ValueError("decisions.jsonl: unexpected trailing decision")


def prepare_recovery(files: RunFiles, on_decision: Callable[[dict[str, Any]], None] | None = None) -> Recovery:
    """Validate all three journals. Project prompt-heavy rows once, keeping only replay inputs."""
    result = Recovery()
    decisions = []

    def record_decision(row: dict[str, Any]) -> None:
        decisions.append({key: row.get(key) for key in (
            "run_id", "turn_index", "decision_id", "decision_type", "player_id", "phase", "final_action")})
        if on_decision:
            on_decision(row)

    try:
        commits = [decode_json(path.read_bytes()) for path in evidence_paths(files.run_dir / "commits")]
        commits.sort(key=lambda commit: commit["events"][0]["seq"])
        for commit in commits:
            if (commit["decision"]["decision_id"] != commit["action"]["decision_id"]
                    or commit["decision"].get("phase") != "decision_resolved"):
                raise ValueError("Conflicting durable action and decision")
        for path, expected, key, replay in (
            (files.actions_path, [c["action"] for c in commits], "decision_id", result.actions),
            (files.decisions_path, [c["decision"] for c in commits], "decision_id", None),
            (files.events_path, [e for c in commits for e in c["events"]], "seq", result.events),
        ):
            expected_ids = {row[key] for row in expected}
            if len(expected_ids) != len(expected):
                raise ValueError(f"Duplicate records in commits for {path.name}")
            seen: set[Any] = set()
            matched = 0
            for row in iter_jsonl_strict(path):
                if replay is None:
                    record_decision(row)
                    if row.get("phase") != "decision_resolved":
                        continue
                else:
                    replay.append(row)
                identity = row[key]
                if identity in seen:
                    raise ValueError(f"Duplicate records in {path.name}")
                seen.add(identity)
                if identity not in expected_ids:
                    if commits and key == "decision_id":
                        raise ValueError(f"Unknown committed record in {path.name}")
                    continue  # Events from automatic steps have no action commit.
                if identity != expected[matched][key]:
                    raise ValueError(f"Missing or reordered record in {path.name} is not an append tail")
                if row != expected[matched]:
                    raise ValueError(f"Conflicting committed record in {path.name}")
                matched += 1
            last_seq = max(seen, default=0) if key == "seq" else None
            for row in expected[matched:]:
                if last_seq is not None:
                    if row[key] != last_seq + 1:
                        raise ValueError("Missing event is not a contiguous append tail")
                    last_seq = row[key]
                result.repairs.append((path, row))
                if replay is not None:
                    replay.append(row)
                else:
                    record_decision(row)
        requests = [event for event in result.events if event.get("type") == "LLM_DECISION_REQUESTED"]
        if len(requests) > len(result.actions) and requests[-1] is not result.events[-1]:
            # A stop closes the stream without inventing a reply to the pending menu.
            if not (result.events[-1].get("type") == "GAME_ENDED" and requests[-1] is result.events[-2]
                    and (files.run_dir / "operator_stop.json").exists()):
                raise ValueError("Pending decision is not the last recorded event")
        validate_decisions(requests, result.actions, decisions)
        result.pending_started = bool(decisions and decisions[-1]["phase"] == "decision_started")
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValueError(f"Malformed committed journal: {exc}") from exc
    return result


def repair_committed_tails(files: RunFiles) -> None:
    prepare_recovery(files).apply()
