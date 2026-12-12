"""Read-only tables for a single saved game. Raw journals remain the replay contract."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import re

from .analysis import TRACE_ANALYZER_VERSION, trace_tables
from .board import Holdings
from .research_logs import ResearchLogs, Row, read_document, read_rows
from .saved_usage import usage_tables

Tables = dict[str, list[Row]]


def _state_tables(run: Path, summary: Row, hashes: dict[str, str], board: Row, closing: list[Row]) -> Tables:
    holdings = Holdings(board)
    players = summary["players"]
    states: list[Row] = []
    properties: list[Row] = []
    bank: list[Row] = []
    files = []
    for path in (run / "state").glob("turn_*.json"):
        match = re.fullmatch(r"turn_(\d{4,})(?:_snapshot_(\d{4,}))?\.json", path.name)
        if match:
            files.append((int(match[1]), int(match[2] or 0), path))
    canonical: set[int] = set()
    terminal = False
    supply = None
    final_deeds = {d["space_index"]: d for d in closing}
    for turn, variant, path in sorted(files):
        if terminal:
            raise ValueError(f"{path.name}: snapshot after game end")
        relative = "state/" + path.name
        snapshot = read_document(run, relative, hashes)
        if snapshot["run_id"] != summary["run_id"] or snapshot["turn_index"] != turn:
            raise ValueError(f"{relative}: inconsistent run or turn")
        ended = snapshot["phase"] == "GAME_OVER"
        if not variant:
            if turn in canonical or path.name != f"turn_{turn:04d}.json":
                raise ValueError(f"Ambiguous canonical snapshot for turn {turn}")
            canonical.add(turn)
        elif not ended:
            continue
        if ended and (terminal or turn != summary["turn_count"]):
            raise ValueError(f"{relative}: inconsistent terminal snapshot")
        terminal |= ended
        meta = {"turn_index": turn, "phase": snapshot["phase"], "active_player_id": snapshot.get("active_player_id"),
                "snapshot_file": path.name, "canonical": not variant, "terminal": ended}
        bank.append({**meta, "houses_remaining": snapshot["bank"]["houses_remaining"],
                     "hotels_remaining": snapshot["bank"]["hotels_remaining"]})
        if len(snapshot["board"]) != len(board["spaces"]):
            raise ValueError(f"{relative}: board does not cover the contract")
        for space, spec in zip(snapshot["board"], board["spaces"], strict=True):
            index, owner = space["index"], space["owner_id"]
            if type(index) is not int or any(space[k] != spec[k] for k in ("index", "price", "name", "group", "kind")):
                raise ValueError(f"{relative}: board contract differs at {index}")
            if (type(space["mortgaged"]) is not bool or type(space["hotel"]) is not bool
                    or type(space["houses"]) is not int or not 0 <= space["houses"] <= 4
                    or (space["hotel"] and space["houses"])
                    or (owner is None and (space["mortgaged"] or space["houses"] or space["hotel"]))):
                raise ValueError(f"{relative}: invalid asset at {index}")
            if index not in holdings.deeds:
                if owner is not None:
                    raise ValueError(f"{relative}: owner of non-deed")
                continue
            deed = holdings.deeds[index]
            if owner is not None and owner not in players:
                raise ValueError(f"{relative}: invalid asset owner at {index}")
            if ended and any(space[k] != final_deeds[index][k] for k in ("owner_id", "mortgaged", "houses", "hotel")):
                raise ValueError(f"{relative}: event ledger disagrees with deed {index}")
            deed.owner_id, deed.houses = owner, space["houses"]
            deed.hotel, deed.mortgaged = space["hotel"], space["mortgaged"]
            if owner is not None:
                properties.append({**meta, "space_index": index, "space_name": board["spaces"][index]["name"],
                                   "space_kind": deed.kind, "space_group": deed.group, "price": deed.price,
                                   "owner_id": owner, "mortgaged": deed.mortgaged, "houses": deed.houses,
                                   "hotel": deed.hotel})
        inventory = bank[-1]
        if any(type(inventory[k]) is not int or inventory[k] < 0 for k in ("houses_remaining", "hotels_remaining")):
            raise ValueError(f"{relative}: invalid bank inventory")
        stock = (inventory["houses_remaining"] + sum(d.houses for d in holdings.deeds.values()),
                 inventory["hotels_remaining"] + sum(d.hotel for d in holdings.deeds.values()))
        if supply is not None and supply != stock:
            raise ValueError(f"{relative}: building inventory changed")
        supply = stock
        if sorted(p["player_id"] for p in snapshot["players"]) != sorted(players):
            raise ValueError(f"{relative}: incorrect player roster")
        for p in snapshot["players"]:
            pid = p["player_id"]
            owned = holdings.owned(pid)
            price = sum(d.price for d in owned)
            buildings = sum(d.building_value for d in owned)
            loans = sum(d.mortgage_liability for d in owned)
            if type(p["cash"]) is not int or (ended and players[pid]["cash"] != p["cash"]):
                raise ValueError(f"{relative}: inconsistent cash")
            if ended:
                totals = {"net_worth_estimate": p["cash"] + price + buildings - loans,
                          "property_value_estimate": price, "building_value_estimate": buildings,
                          "mortgage_liability_estimate": loans}
                if ("bankrupt" in p and p["bankrupt"] is not players[pid].get("bankrupt")) or any(
                    players[pid].get(k, v) != v for k, v in totals.items()
                ):
                    raise ValueError(f"{relative}: terminal balances differ from summary")
            states.append({**meta, **{k: p.get(k) for k in ("player_id", "cash", "position", "in_jail", "jail_turns",
                                                             "doubles_count", "bankrupt")},
                           "property_value": price, "building_value": buildings, "mortgage_liability": loans,
                           "net_worth_estimate": p["cash"] + price + buildings - loans,
                           "property_count": len(owned), "mortgaged_count": sum(d.mortgaged for d in owned),
                           "houses": sum(d.houses for d in owned), "hotels": sum(d.hotel for d in owned)})
    if not terminal or not canonical or any(b["turn_index"] not in canonical for b in bank):
        raise ValueError("Missing terminal or canonical snapshot")
    return {"state_by_turn_player": states, "property_holdings_by_turn": properties, "bank_inventory_by_turn": bank}


def _counts(rows: list[Row], field: str) -> list[Row]:
    items = Counter(row[field] for row in rows)
    return [{field: label, "count": n} for label, n in sorted(items.items(), key=lambda x: (-x[1], x[0]))]


def _player(config: Row, final: Row) -> Row:
    provider, reasoning = config.get("provider") or {}, config.get("reasoning") or {}
    return {
        "player_id": config["player_id"], "name": config.get("name", final.get("name")),
        "openrouter_model_id": config.get("openrouter_model_id"), "model_display_name": config.get("model_display_name"),
        "provider_only": provider.get("only"), "provider_allow_fallbacks": provider.get("allow_fallbacks"),
        "reasoning_effort": reasoning.get("effort"), "bankrupt": final.get("bankrupt"),
        "turns_played": final.get("turns_played"),
        **{"final_" + k: final.get(k) for k in ("cash", "net_worth_estimate", "property_value_estimate",
                                                "building_value_estimate", "mortgage_liability_estimate")},
    }


def _action(action: Row) -> Row:
    return {k: action[k] for k in ("decision_id", "action", "args", "public_message") if k in action}


def saved_tables(run: Path, logs: ResearchLogs, summary: Row, hashes: dict[str, str], name: str,
                 closing: list[Row], execution: Row | None) -> Tables:
    last = logs.events[-1]
    if (last["type"] != "GAME_ENDED" or last["payload"].get("reason") != summary["reason"]
            or last["turn_index"] != summary["turn_count"]):
        raise ValueError("Final event and summary disagree")
    configs = read_document(run, "players.json", hashes)["players"]
    roster = {c["player_id"]: c for c in configs}
    if len(roster) != len(configs) or roster.keys() != summary["players"].keys():
        raise ValueError("Duplicate or missing player")
    players = [_player(config, summary["players"][pid]) for pid, config in roster.items()]
    decisions = []
    for d in logs.decisions.values():
        attempts, action = d["attempts"], d["final_action"]
        decisions.append({
            "decision_row_index": d["source_line"] - 1, "source_line": d["source_line"],
            **{k: d.get(k) for k in ("decision_id", "phase", "turn_index", "decision_type", "player_id",
                                     "openrouter_model_id", "fallback_used", "retry_used", "latency_ms")},
            "attempts": len(attempts), "retry_count": max(0, len(attempts) - 1),
            "validation_errors": [a.get("validation_errors") or [] for a in attempts],
            "selected_action_type": action["action"], "selected_action": _action(action),
        })
    events = [{
        **{k: e[k] for k in ("seq", "turn_index", "event_id", "source_decision_id")},
        "payload": {k: v for k, v in e["payload"].items() if k not in {"thought", "private_thought"}},
        "event_type": e["type"], "player_id": e["actor"].get("player_id"), "actor_kind": e["actor"]["kind"],
    } for e in logs.events]
    actions = [{**{k: a.get(k) for k in ("decision_id", "actor_player_id", "decision_type", "turn_index")},
                "action": _action(a["action"])} for a in logs.actions]
    costs, usage_rows = usage_tables(run, logs, hashes, roster, execution)
    turns = Counter(e["turn_index"] for e in events)
    state = _state_tables(run, summary, hashes, logs.board, closing)
    stats, usage = summary.get("decision_stats") or {}, summary.get("token_usage") or {}
    summary_row = {
        "saved_game": name, "run_id": logs.run_id, "winner_player_id": summary.get("winner_player_id"),
        **logs.source_status,
        "turn_count": summary["turn_count"], "end_reason": summary["reason"],
        "total_decisions": len(decisions), "decision_starts": logs.starts, "decision_rows": len(decisions),
        "invalid_attempts": sum(bool(errors) for d in decisions for errors in d["validation_errors"]),
        "fallbacks": sum(bool(d["fallback_used"]) for d in decisions),
        "summary_total_cost": usage.get("total_cost"), "summary_total_tokens": usage.get("total_tokens"),
        **costs, "action_rows": len(actions), "event_rows": len(events),
        "state_snapshots": sum(b["canonical"] for b in state["bank_inventory_by_turn"]),
    }
    if stats.get("total_decisions", len(decisions)) != len(decisions):
        raise ValueError("Summary decision count differs from the journals")
    # An exported queue must point at its own findings. The raw run can
    # contain older analyzer IDs and need not be included with the tables.
    traces = trace_tables(logs, {k: k + ".csv" for k in ("events", "decisions", "trace_findings", "failure_findings")})
    if (run / "review_queue.jsonl").is_file():
        prior = read_rows(run, "review_queue.jsonl", hashes)
        traces["prior_review_queue"] = [r for r in prior if r.get("origin") != TRACE_ANALYZER_VERSION]
    return {
        "run_summary": [summary_row], "players": players, "decisions": decisions, "events": events, "actions": actions,
        "decision_type_counts": _counts(decisions, "decision_type"), "event_counts": _counts(events, "event_type"),
        "events_by_turn": [{"turn_index": t, "events": n} for t, n in sorted(turns.items())],
        **state, **traces, **usage_rows,
    }
