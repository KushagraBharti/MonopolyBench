"""Project recorded replay artifacts for the inspector. Never simulate a board here."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from monopoly_telemetry import RunFiles, build_review_summary, read_review_labels
from monopoly_telemetry.run_files import read_json_object
from monopoly_telemetry.writer_jsonl import iter_jsonl_strict
from .saved_runs import snapshot_names


def _first(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _steps(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for step in iter_jsonl_strict(path, allow_partial_tail=True):
        # A saved step can contain both a flat view and the full event envelope.
        # Keep the recorded payload and identity exactly once, including zeroes.
        event = _first(step.get("event"), {})
        if not isinstance(event, dict):
            raise ValueError("Malformed replay event")
        payload = _first(step.get("payload"), event.get("payload"), {})
        if not isinstance(payload, dict):
            raise ValueError("Malformed replay payload")
        if type(step.get("step_index")) is not int or step["step_index"] < 0 or (
            rows and step["step_index"] <= rows[-1]["step_index"]
        ):
            raise ValueError("Missing or out-of-order replay step")
        rows.append({
            "step_index": step["step_index"],
            "event_seq": _first(step.get("event_seq"), step.get("seq"), event.get("seq")),
            "event_type": step.get("event_type") or step.get("type") or event.get("type") or "UNKNOWN",
            "turn_index": _first(step.get("turn_index"), event.get("turn_index")),
            "event_id": _first(step.get("event_id"), event.get("event_id")),
            "ts_ms": _first(step.get("ts_ms"), event.get("ts_ms")),
            "actor": _first(step.get("actor"), event.get("actor")),
            "decision_id": step.get("decision_id") or payload.get("decision_id"),
            "payload": payload,
        })
    return rows


def _link_checkpoints(files: RunFiles, names: list[str], steps: list[dict[str, Any]]) -> None:
    # The runner writes a checkpoint for each request. The first may own
    # turn_NNNN.json, with subsequent requests in numbered decision variants.
    by_turn: dict[int, list[str]] = defaultdict(list)
    requests: dict[int, list[str]] = defaultdict(list)
    for name in names:
        by_turn[int(name.split("_")[1].split(".")[0])].append(name)
    for step in steps:
        if step["event_type"] == "LLM_DECISION_REQUESTED" and step["decision_id"]:
            requests[step["turn_index"]].append(step["decision_id"])
    links: dict[tuple[int, str], str] = {}
    for turn, ids in requests.items():
        candidates = by_turn.get(turn, [])
        variants = [name for name in candidates if "_decision_" in name]
        if any(int(name.rsplit("_", 1)[1][:-5]) != index for index, name in enumerate(variants, 1)):
            continue
        if len(ids) == len(variants) + 1 and candidates:
            first = candidates[0]
            if "_decision_" not in first and read_json_object(files.snapshots_dir / first).get("phase") == "AWAITING_DECISION":
                variants.insert(0, first)
        # Do not manufacture links if a saved game has missing checkpoints.
        if len(variants) == len(ids) and len(set(ids)) == len(ids):
            links.update(((turn, key), name) for key, name in zip(ids, variants, strict=True))
    for step in steps:
        key = (step["turn_index"], step["decision_id"])
        if key in links:
            step["checkpoint"] = links[key]
        if step["event_type"] == "GAME_ENDED":
            for name in reversed(by_turn.get(step["turn_index"], [])):
                if read_json_object(files.snapshots_dir / name).get("phase") == "GAME_OVER":
                    step["checkpoint"] = name
                    break


def _findings(path: Path) -> list[dict[str, Any]]:
    fields = ("finding_id", "finding_type", "severity", "decision_id", "turn_index", "player_id", "model_id",
              "event_seq", "event_seq_start", "event_seq_end", "summary")
    return [{key: row[key] for key in fields if key in row}
            for row in iter_jsonl_strict(path, allow_partial_tail=True)]


def replay_view(files: RunFiles) -> dict[str, Any]:
    if any(path.is_symlink() for path in (
        files.replay_steps_path, files.replay_flags_path, files.replay_report_path, files.trace_findings_path,
        files.failure_findings_path, files.review_queue_path, files.reviews_dir, files.review_labels_path,
    )):
        raise ValueError("Expected a self-contained replay")
    steps = _steps(files.replay_steps_path)
    names = snapshot_names(files)
    _link_checkpoints(files, names, steps)
    labels = read_review_labels(files)
    flags = iter_jsonl_strict(files.replay_flags_path, allow_partial_tail=True)
    return {
        "schema_version": "v1", "replay_view_version": "replay_view_v1", "run_id": files.run_id,
        "steps": steps, "snapshots": names,
        "flagged_steps": [row["step_index"] for row in flags if type(row.get("step_index")) is int],
        "trace": _findings(files.trace_findings_path), "failures": _findings(files.failure_findings_path),
        "queue": list(iter_jsonl_strict(files.review_queue_path, allow_partial_tail=True)),
        "labeled_items": sorted({label["queue_item_id"] for label in labels if label.get("queue_item_id")}),
        "summary": build_review_summary(files, labels), "report": read_json_object(files.replay_report_path),
    }
