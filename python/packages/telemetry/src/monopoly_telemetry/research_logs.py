"""Shared, read-only joins for the trace, game and negotiation exports."""
from __future__ import annotations

from collections.abc import Iterator
import csv
from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from .board import load_board_spec, normalize_space_key
from .writer_jsonl import decode_json, iter_jsonl_strict

Row = dict[str, Any]
SOURCE_FIELDS = ("terminal_game", "completion_confirmed", "replay_report_version", "replay_status",
                 "replay_hash_matched")
TERMINALS = {
    "TRADE_PROPOSED": {"TRADE_ACCEPTED", "TRADE_REJECTED", "TRADE_EXPIRED"},
    "AUCTION_STARTED": {"AUCTION_ENDED"},
}


@dataclass
class ResearchLogs:
    run_id: str
    events: list[Row]
    decisions: dict[str, Row]
    actions: list[Row]
    hashes: dict[str, str]
    starts: int
    source_status: Row
    pending: str | None = None

    @cached_property
    def board(self) -> Row:
        """Use one contract for all tables of this export, without caching between runs."""
        return load_board_spec()

    @cached_property
    def prices(self) -> dict[str, int]:
        return {normalize_space_key(s["name"]): s["price"] for s in self.board["spaces"] if s["price"] is not None}


def read_document(run: Path, name: str, hashes: dict[str, str]) -> Row:
    data = (run / name).read_bytes()
    document = decode_json(data)
    if not isinstance(document, dict):
        raise ValueError(f"{run / name}: expected object")
    hashes[name] = sha256(data).hexdigest()
    return document


def read_rows(run: Path, name: str, hashes: dict[str, str]) -> Iterator[Row]:
    if not (run / name).is_file():
        raise FileNotFoundError(run / name)
    digest = sha256()
    yield from iter_jsonl_strict(run / name, observe_bytes=digest.update)
    hashes[name] = digest.hexdigest()


def status_label(status: Row) -> str:
    verdict = status["replay_status"] or "unavailable"
    if status["replay_status"] and not status["replay_hash_matched"]:
        verdict += " (no source hash)"
    marker = {None: "absent", False: "incomplete", True: "complete"}[status["completion_confirmed"]]
    return f"Recorded replay {verdict} · completion marker {marker}"


def _check_stream_reports(run: Path, replay: Row, hashes: dict[str, str]) -> None:
    for kind in ("state", "artifact"):
        detail = read_document(run, f"{kind}_replay_report.json", hashes)
        if (detail.get("report_kind") != kind
                or any(detail.get(k) != replay.get(k) for k in ("run_id", "original_event_count"))
                or any(detail.get(k) != replay.get(f"{kind}_{k}")
                       for k in ("status", "original_canonical_hash", "replay_canonical_hash", "first_mismatch_index"))):
            raise ValueError(f"Contradictory {kind} replay report")
        if detail.get("status") == "passed" and (
            detail.get("attempted") is not True or detail.get("first_mismatch_index") is not None
            or not detail.get("original_canonical_hash")
            or detail["original_canonical_hash"] != detail.get("replay_canonical_hash")
            or detail.get("original_compared_event_count") != detail.get("replay_compared_event_count")
        ):
            raise ValueError(f"Contradictory {kind} replay pass")
    expected = ("failed" if replay.get("state_status") != "passed" else
                "passed" if replay.get("artifact_status") == "passed" else "state_passed_artifact_failed")
    if replay["status"] != expected:
        raise ValueError("Aggregate replay verdict differs from its component reports")


def _source_status(run: Path, events: list[Row], hashes: dict[str, str]) -> Row:
    """Bind saved verdicts to the source journal before annotating its events."""
    run_id = events[0]["run_id"]
    terminal = events[-1]["type"] == "GAME_ENDED"
    replay: Row = {}
    matched = None
    if (run / "replay_report.json").is_file():
        replay = read_document(run, "replay_report.json", hashes)
        version = replay.get("replay_report_version")
        if (replay.get("run_id") != run_id or version not in ("replay_report_v1", "replay_report_v2")
                or type(replay.get("original_event_count")) is not int or replay["original_event_count"] != len(events)
                or replay.get("status") not in ("failed", "passed", "state_passed_artifact_failed")):
            raise ValueError("Replay report differs from journal identity, version or event count")
        if version == "replay_report_v2":
            _check_stream_reports(run, replay, hashes)
        # The replay contract hashes canonical lines with no final newline.
        stream = sha256()
        for i, event in enumerate(events):
            if i:
                stream.update(b"\n")
            stream.update(json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())
        prefix = "artifact_" if version == "replay_report_v2" else ""
        original = replay.get(prefix + "original_canonical_hash")
        if original is not None and original != stream.hexdigest():
            raise ValueError("Replay report belongs to a different event stream")
        matched = original is not None
        if replay["status"] == "passed" and (
            not terminal or replay.get("attempted") is not True or not matched
            or replay.get("first_mismatch_index") is not None or replay.get("error")
            or any(replay.get(k) for k in ("missing_actions", "extra_actions", "decision_id_mismatch",
                                           "missing_events", "extra_events"))
            or original != replay.get(prefix + "replay_canonical_hash")
            or type(replay.get("replay_event_count")) is not int
            or replay.get("replay_event_count") != len(events)
        ):
            raise ValueError("Contradictory replay pass")
    complete = None
    if (run / "completion.json").is_file():
        marker = read_document(run, "completion.json", hashes)
        complete = marker.get("complete")
        if (marker.get("run_id") != run_id or type(complete) is not bool
                or marker.get("replay_status") != replay.get("status")
                or (complete and (not terminal or marker.get("finalized") is not True or replay.get("status") != "passed"))):
            raise ValueError("Completion marker and replay evidence disagree")
    return {"terminal_game": terminal, "completion_confirmed": complete,
            "replay_report_version": replay.get("replay_report_version"), "replay_status": replay.get("status"),
            "replay_hash_matched": matched}


def write_csv(path: Path, rows: list[Row]) -> None:
    """Emit all columns, including keys first introduced by a later row."""
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v, sort_keys=True, separators=(",", ":"), allow_nan=False)
                             if isinstance(v, (dict, list)) else v for k, v in row.items()})


def _delivery(attempt: Row, reply: Row) -> str | None:
    """Preserve the gateway evidence before dropping large response bodies."""
    choices = reply.get("choices")
    for part in (reply, *choices) if isinstance(choices, list) else (reply,):
        if not isinstance(part, dict):
            continue
        error = part.get("error")
        if (error or isinstance(error, dict) or part.get("finish_reason") == "error"
                or part.get("native_finish_reason") == "error"):
            for key in ("finish_reason", "native_finish_reason"):
                if isinstance(part.get(key), str):
                    attempt[key] = part[key]
            if isinstance(error, dict) and type(error.get("code")) in (int, str):
                attempt["provider_error_code"] = error["code"]
            return "provider_error"
    if attempt.get("error_type") == "invalid_json":
        return "unreadable_response"
    status = attempt.get("openrouter_status_code")
    if attempt.get("error_type") or attempt.get("outcome") == "infrastructure_failure" or (
            type(status) is int and status >= 400):
        return "request_failed"
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        failed = attempt.get("outcome") in ("malformed", "illogical") or attempt.get("validation_errors")
        if choices[0].get("finish_reason") == "length" and failed:
            attempt["finish_reason"] = "length"
            return "response_truncated"
    return None


def _compact(decision: Row, review: bool) -> Row:
    # Prompt copies and raw generations dominate the log. Keep only the fields
    # needed after the current line has been validated and fingerprinted.
    fields = ("decision_id", "turn_index", "phase", "decision_type", "player_id", "openrouter_model_id",
              "model_display_name", "fallback_used", "fallback_reason", "applied", "latency_ms",
              "retry_used", "final_action", "emitted_event_ids", "emitted_event_seq_start", "emitted_event_seq_end")
    row = {key: decision[key] for key in fields if key in decision}
    attempts = []
    for a in decision.get("attempts", []):
        if not isinstance(a, dict):
            raise ValueError(f"Invalid attempt in {row['decision_id']}")
        keys = ["outcome", "reason", "validation_errors", "response_condition", "requested_model", "call_id",
                "error_type", "openrouter_status_code"]
        if review:
            keys += ["assistant_content", "parsed_tool_call", "parsed_tool_calls"]
        item = {k: a[k] for k in keys if k in a}
        raw = a.get("raw_response")
        if isinstance(raw, dict):
            item["response_model"] = raw.get("model")
        if issue := _delivery(item, raw if isinstance(raw, dict) else {}):
            item["delivery_issue"] = issue
        attempts.append(item)
    row["attempts"] = attempts
    return row


def _identifier(row: Row, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"Missing {key} in research log")
    return value


def _stop_marker(run: Path, events: list[Row], hashes: dict[str, str], *, actions: bool) -> Row | None:
    path = run / "operator_stop.json"
    if not path.exists():
        return None
    if actions:
        raise ValueError("Operator-stopped runs are diagnostic only")
    marker = read_document(run, path.name, hashes)
    last = events[-1]
    if (marker.keys() != {"schema_version", "run_id", "reason", "action_count", "event_count"}
            or marker["schema_version"] != "v1" or marker["run_id"] != events[0]["run_id"]
            or type(marker["action_count"]) is not int or type(marker["event_count"]) is not int
            or marker["event_count"] != (0 if len(events) == 2 else len(events) - 1)
            or last["type"] != "GAME_ENDED" or events[0]["type"] != "GAME_STARTED"
            or marker["reason"] != last["payload"].get("reason")
            or not isinstance(marker["reason"], str) or not marker["reason"].strip()
            or marker["reason"] in {"TURN_LIMIT", "BANKRUPTCY"}):
        raise ValueError("Operator stop does not match the event boundary")
    return marker


def read_logs(run: Path, *, actions: bool = True, review: bool = False) -> ResearchLogs:
    """Join by explicit identities. Never infer a decision from turn number or list position."""
    hashes: dict[str, str] = {}

    events = list(read_rows(run, "events.jsonl", hashes))
    if not events:
        raise ValueError(f"{run}: empty event log")
    run_id = _identifier(events[0], "run_id")
    by_event: dict[str, Row] = {}
    last = -1
    for index, event in enumerate(events):
        eid = _identifier(event, "event_id")
        seq = event.get("seq")
        if event.get("run_id") != run_id or eid in by_event or type(seq) is not int or seq <= last:
            raise ValueError(f"{run_id}: duplicate, foreign or unordered event {eid}")
        if not isinstance(event.get("payload"), dict) or not isinstance(event.get("type"), str) or not event["type"]:
            raise ValueError(f"{run_id}: incomplete event {eid}")
        if actions and (seq != index or (event["type"] == "GAME_ENDED" and event is not events[-1])):
            raise ValueError(f"{run_id}: journal gap or early end at {eid}")
        by_event[eid] = event
        last = seq

    decisions: dict[str, Row] = {}
    starts: dict[str, tuple[Any, ...]] = {}
    started = 0
    emitted: dict[str, str] = {}
    requested = [_identifier(e["payload"], "decision_id") for e in events if e["type"] == "LLM_DECISION_REQUESTED"]
    stop = _stop_marker(run, events, hashes, actions=actions)
    # A stopped run may end at a menu, before a provider call or while
    # waiting for a valid response. Only that exact last request can be open.
    pending = requested.pop() if stop and events[-2]["type"] == "LLM_DECISION_REQUESTED" else None
    # A game can finish without reaching a single decision. The live writer
    # creates journals lazily. Missing records otherwise invalidate the export.
    journal = read_rows(run, "decisions.jsonl", hashes) if requested or (run / "decisions.jsonl").exists() else ()
    for line, d in enumerate(journal, 1):
        key = _identifier(d, "decision_id")
        identity = tuple(d.get(k) for k in ("player_id", "turn_index", "decision_type", "openrouter_model_id"))
        if d.get("run_id") != run_id or key in decisions or identity != starts.get(key, identity):
            raise ValueError(f"{run_id}: conflicting or repeated decision {key} on line {line}")
        if d.get("phase") == "decision_started":
            started += 1
            starts[key] = identity
            continue
        if d.get("phase") != "decision_resolved":
            raise ValueError(f"{run_id}: unknown decision phase on line {line}")
        decision = _compact(d, review)
        decision["source_line"] = line
        decisions[key] = decision
        ids = decision.get("emitted_event_ids", [])
        if not isinstance(ids, list):
            raise ValueError(f"{key}: invalid event references")
        for eid in ids:
            if eid in emitted or eid not in by_event:
                raise ValueError(f"{key}: missing or multiply claimed event {eid}")
            emitted[eid] = key
        if ids:
            seqs = [by_event[eid]["seq"] for eid in ids]
            if any(left + 1 != right for left, right in zip(seqs, seqs[1:])):
                raise ValueError(f"{key}: noncontiguous emitted events")
            for field, eid in (("start", ids[0]), ("end", ids[-1])):
                expected = by_event[eid]["seq"]
                if decision.setdefault(f"emitted_event_seq_{field}", expected) != expected:
                    raise ValueError(f"{key}: event range mismatch")
            evidence = [eid for eid in ids if by_event[eid]["type"] != "LLM_DECISION_REQUESTED"]
            decision["evidence_event_ids"] = evidence
            if evidence:
                decision["evidence_end"] = by_event[evidence[-1]]["seq"]
    if stop and (len(decisions) != stop["action_count"] or pending in decisions):
        raise ValueError(f"{run_id}: incorrect operator stop action count or pending request")
    if pending and pending in starts:
        p = events[-2]["payload"]
        if starts.pop(pending)[:3] != (p["player_id"], events[-2]["turn_index"], p["decision_type"]):
            raise ValueError(f"{pending}: stopped request and start differ")
    if (starts or actions) and starts.keys() != decisions.keys():
        raise ValueError(f"{run_id}: incomplete start/resolution join")
    if requested != list(decisions):
        raise ValueError(f"{run_id}: incomplete request/resolution join")
    status = _source_status(run, events, hashes) if actions else {}
    for event in events:
        # One move can emit the request for the *next* decision. That request
        # identifies its own subject. Do not label it with the preceding move.
        direct = event["payload"].get("decision_id")
        cause = emitted.get(event["event_id"])
        if direct is not None and not (direct == pending and event is events[-2]):
            if not isinstance(direct, str) or direct not in decisions:
                raise ValueError(f"{run_id}: unrecognized decision on {event['event_id']}")
            if event["type"] == "LLM_DECISION_REQUESTED":
                subject = decisions[direct]
                if event.get("turn_index") != subject["turn_index"] or any(
                    event["payload"].get(k) != subject.get(k) for k in ("player_id", "decision_type")
                    if k in event["payload"]
                ):
                    raise ValueError(f"{direct}: request and resolution differ")
        if direct and cause and cause != direct and event["type"] != "LLM_DECISION_REQUESTED":
            raise ValueError(f"{run_id}: inconsistent decision for {event['event_id']}")
        event["source_decision_id"] = direct or cause

    applied = []
    if actions:
        if decisions or (run / "actions.jsonl").exists():
            applied = list(read_rows(run, "actions.jsonl", hashes))
        _check_actions(applied, decisions, run_id)
    return ResearchLogs(run_id, events, decisions, applied, hashes, started, status, pending)


def _same_action(left: Any, right: Any) -> bool:
    """Match decoded payloads without equating a Boolean with a count or a price."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same_action(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_action(a, b) for a, b in zip(left, right))
    return bool(left == right)


def _check_actions(actions: list[Row], decisions: dict[str, Row], run_id: str) -> None:
    if len(actions) != len(decisions):
        raise ValueError("Action and resolution counts differ")
    for row, (expected, d) in zip(actions, decisions.items(), strict=True):
        key = _identifier(row, "decision_id")
        if key != expected or row.get("run_id", run_id) != run_id:
            raise ValueError(f"Out-of-order or unmatched action {key}")
        action = row.get("action")
        if (d.get("applied") is not True or not isinstance(action, dict)
                or not isinstance(action.get("action"), str) or not action["action"]
                or row.get("actor_player_id") != d.get("player_id") or not _same_action(d.get("final_action"), action)
                or action.get("decision_id", key) != key
                or any(row.get(k, d.get(k)) != d.get(k) for k in ("decision_type", "turn_index"))):
            raise ValueError(f"{key}: action differs from resolution")


def episodes(events: list[Row], opening: str) -> Iterator[tuple[list[Row], str | None]]:
    """A trade or auction is serial. Each missing terminal stays visible as a censored episode."""
    prefix = opening.split("_")[0] + "_"
    closed = TERMINALS[opening]
    active: list[Row] = []
    for event in events:
        kind = event["type"]
        if not kind.startswith(prefix):
            continue
        if kind == opening:
            if active:
                yield active, "SUPERSEDED"
            active = [event]
            continue
        if not active:
            raise ValueError(f"{event['event_id']}: {kind} without {opening}")
        first = active[0]["payload"]
        fields = ("initiator_player_id", "counterparty_player_id") if opening == "TRADE_PROPOSED" else ("property_space",)
        if any(event["payload"].get(k, first.get(k)) != first.get(k) for k in fields):
            raise ValueError(f"{event['event_id']}: changed participants or auction property")
        active.append(event)
        if kind in closed:
            yield active, None
            active = []
    if active:
        yield active, "OPEN_AT_RUN_END"


Bundle = tuple[int, tuple[str, ...], int]


def _bundle(row: Row) -> Bundle:
    props = row.get("properties")
    cash, cards = row.get("cash"), row.get("get_out_of_jail_cards")
    if (type(cash) is not int or cash < 0 or type(cards) is not int or cards < 0 or not isinstance(props, list)
            or not all(isinstance(p, str) and normalize_space_key(p) for p in props)):
        raise ValueError("Incomplete or malformed trade bundle")
    deeds = tuple(sorted(normalize_space_key(p) for p in props))
    if len(set(deeds)) != len(deeds):
        raise ValueError("Repeated deed within a trade bundle")
    return cash, deeds, cards


def terms(row: Row) -> tuple[Bundle, Bundle]:
    return _bundle(row["offer"]), _bundle(row["request"])


def trades(events: list[Row]) -> Iterator[tuple[list[Row], str | None, int]]:
    """Validate each serial negotiation and compare terms from the initiator's perspective."""
    for thread, stop in episodes(events, "TRADE_PROPOSED"):
        first = thread[0]["payload"]
        parties = (_identifier(first, "initiator_player_id"), _identifier(first, "counterparty_player_id"))
        limit = first.get("max_exchanges")
        if parties[0] == parties[1] or type(limit) is not int or limit < 1:
            raise ValueError("Invalid trade participants or exchange limit")
        revisions = 0
        previous = last = None
        for i, event in enumerate(thread):
            kind, payload = event["type"], event["payload"]
            actor = event["actor"]["player_id"]
            terminal = kind in TERMINALS["TRADE_PROPOSED"]
            index = i - int(terminal)
            if (type(payload.get("exchange_index")) is not int or payload["exchange_index"] != index
                    or payload.get("max_exchanges") != limit or index > limit
                    or any(payload.get(k) != first[k] for k in ("initiator_player_id", "counterparty_player_id"))):
                raise ValueError(f"{event['event_id']}: inconsistent exchange")
            side = terms(payload)
            if terminal:
                expired = kind == "TRADE_EXPIRED"
                expected = None if expired else parties[i % 2]
                if actor != expected or side != last or expired != (index == limit):
                    raise ValueError(f"{event['event_id']}: inconsistent trade outcome")
            else:
                if kind not in {"TRADE_PROPOSED", "TRADE_COUNTERED"} or actor != parties[i % 2]:
                    raise ValueError(f"{event['event_id']}: inconsistent proposer")
                current = side if actor == parties[0] else side[::-1]
                revisions += int(previous is not None and previous != current)
                previous, last = current, side
        yield thread, stop, revisions
