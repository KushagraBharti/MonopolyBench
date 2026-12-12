"""Project recorded replay artifacts for the inspector. Never simulate a board here."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from monopoly_telemetry import RunFiles, build_review_summary, read_review_labels
from monopoly_telemetry.review import read_review_queue
from monopoly_telemetry.run_files import read_json_object
from monopoly_telemetry.writer_jsonl import iter_jsonl_strict
from .saved_runs import snapshot_names


def _first(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _rows(path: Path, run_id: str) -> Iterator[dict[str, Any]]:
    for row in iter_jsonl_strict(path, allow_partial_tail=True):
        if row.get("run_id") not in (None, run_id):
            raise ValueError("Playback evidence belongs to a different run")
        yield row


def _steps(files: RunFiles) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for step in _rows(files.replay_steps_path, files.run_id):
        # A saved step can contain both a flat view and the full event envelope.
        # Keep the recorded payload and identity exactly once, including zeroes.
        event = _first(step.get("event"), {})
        if not isinstance(event, dict) or event.get("run_id") not in (None, files.run_id):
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


def _link_resolutions(files: RunFiles, steps: list[dict[str, Any]]) -> None:
    """Link effects to the recorded request without rewriting the original event."""
    index = read_json_object(files.decision_index_path)
    decisions = index.get("decisions")
    if index.get("run_id") != files.run_id or not isinstance(decisions, list):
        return
    ranges = {
        row["decision_id"]: (row["event_seq_start"], row["event_seq_end"])
        for row in decisions if isinstance(row, dict) and isinstance(row.get("decision_id"), str)
        and type(row.get("event_seq_start")) is int and type(row.get("event_seq_end")) is int
    }
    request = None
    end = None
    for step in steps:
        seq = step["event_seq"]
        key = step["decision_id"]
        if step["event_type"] == "LLM_DECISION_REQUESTED":
            # Applying one decision may emit the next request as its last event.
            request = step if isinstance(key, str) and key in ranges else None
            end = None
            continue
        if request is None:
            continue
        if end is None:
            start, end = ranges[request["decision_id"]]
            if step["event_type"] != "LLM_DECISION_RESPONSE" or key != request["decision_id"] or seq != start:
                request = None
                continue
        if type(seq) is not int or seq > end or key not in (None, request["decision_id"]):
            request = None
            continue
        step["request_step"] = request["step_index"]


def _findings(path: Path, run_id: str) -> list[dict[str, Any]]:
    fields = ("finding_id", "finding_type", "severity", "decision_id", "turn_index", "player_id", "model_id",
              "event_seq", "event_seq_start", "event_seq_end", "summary")
    return [{key: row[key] for key in fields if key in row}
            for row in _rows(path, run_id)]


def replay_view(files: RunFiles) -> dict[str, Any]:
    if any(path.is_symlink() for path in (
        files.replay_steps_path, files.replay_flags_path, files.replay_report_path, files.trace_findings_path,
        files.failure_findings_path, files.review_queue_path, files.reviews_dir, files.review_labels_path, files.decision_index_path,
    )):
        raise ValueError("Expected a self-contained replay")
    steps = _steps(files)
    report = read_json_object(files.replay_report_path)
    if report.get("run_id") not in (None, files.run_id):
        raise ValueError("Replay report belongs to a different run")
    # Current successful reports describe one playback step per source event.
    # Preserve diagnostic partial rows when verification failed or never ran.
    if report.get("replay_report_version") == "replay_report_v2" and report.get("status") == "passed":
        if (type(report.get("original_event_count")) is not int or report["original_event_count"] != len(steps)
                or not steps or steps[0]["step_index"] != 0 or steps[-1]["step_index"] != len(steps) - 1):
            raise ValueError("Replay step count differs from the recorded event count")
    names = snapshot_names(files)
    _link_checkpoints(files, names, steps)
    _link_resolutions(files, steps)
    labels = read_review_labels(files)
    flags = _rows(files.replay_flags_path, files.run_id)
    return {
        "schema_version": "v1", "replay_view_version": "replay_view_v1", "run_id": files.run_dir.name,
        "steps": steps, "snapshots": names,
        "flagged_steps": [row["step_index"] for row in flags if type(row.get("step_index")) is int],
        "trace": _findings(files.trace_findings_path, files.run_id),
        "failures": _findings(files.failure_findings_path, files.run_id),
        "queue": read_review_queue(files),
        "labeled_items": sorted({label["queue_item_id"] for label in labels if label.get("queue_item_id")}),
        "summary": build_review_summary(files, labels), "report": report,
    }
