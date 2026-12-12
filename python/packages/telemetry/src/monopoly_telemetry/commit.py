"""Durable action commits and conservative repair of interrupted append tails."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from typing import Any

from .run_files import RunFiles, evidence_paths
from .writer_jsonl import append_jsonl, iter_jsonl_strict


def write_commit(files: RunFiles, action: dict[str, Any], decision: dict[str, Any],
                 events: list[dict[str, Any]]) -> None:
    key = hashlib.sha256(action["decision_id"].encode()).hexdigest()
    path = files.run_dir / "commits" / f"{key}.json"
    record = {"action": action, "decision": decision, "events": events}
    if path.exists() and json.loads(path.read_text(encoding="utf-8")) != record:
        raise ValueError("Conflicting durable action commit")
    files.write_json_artifact(path, record)


@dataclass
class Recovery:
    """Replay these rows before applying any repair to the interrupted run."""
    actions: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    repairs: list[tuple[Path, dict[str, Any]]] = field(default_factory=list)

    def apply(self) -> None:
        for path, row in self.repairs:
            append_jsonl(path, row)


def prepare_recovery(files: RunFiles, on_decision: Callable[[dict[str, Any]], None] | None = None) -> Recovery:
    """Validate all three journals. Project prompt-heavy rows once, keeping only replay inputs."""
    result = Recovery()
    try:
        commits = [json.loads(path.read_bytes()) for path in evidence_paths(files.run_dir / "commits")]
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
                    if on_decision:
                        on_decision(row)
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
                elif on_decision:
                    on_decision(row)
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValueError(f"Malformed committed journal: {exc}") from exc
    return result


def repair_committed_tails(files: RunFiles) -> None:
    prepare_recovery(files).apply()
