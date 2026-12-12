from __future__ import annotations

from collections import Counter
from statistics import median
from typing import Any

from .board import Holdings, load_board_spec
from .run_files import RunFiles, read_json_object
from .usage import _all_attempt_usage_rows, _totals, cost_totals
from .writer_jsonl import read_jsonl_strict


DEFAULT_STARTING_CASH = 1500


def build_summary(run_files: RunFiles) -> dict[str, Any]:
    events = read_jsonl_strict(run_files.events_path)
    decisions = read_jsonl_strict(run_files.decisions_path)
    actions = read_jsonl_strict(run_files.actions_path)
    players_payload = read_json_object(run_files.players_path)
    board_spec = load_board_spec()
    summary = _build_summary_from_logs(
        run_id=run_files.run_id,
        events=events,
        decisions=decisions,
        actions=actions,
        players_payload=players_payload,
        board_spec=board_spec,
    )
    attempts = _all_attempt_usage_rows(run_files, decisions)
    if attempts:
        # Include each physical call once, including generation backfill and calls
        # with no resolution. Decision counts still come from the decision log.
        totals = _totals(attempts)
        summary["token_usage"] = {
            **{key: totals[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
               if totals[key] is not None},
            "total_cost": totals["cost"],
            "known_cost_subtotal": cost_totals(attempts)["known_cost_subtotal"],
        }
    return summary


def turn_owners(events: list[dict[str, Any]]) -> dict[int, str]:
    """A roll or jail decision identifies the turn owner before other seats can respond."""
    owners: dict[int, str] = {}
    for event in events:
        kind = event.get("type")
        if kind not in {"DICE_ROLLED", "LLM_DECISION_REQUESTED"}:
            continue
        turn = event.get("turn_index", 0)
        source = event.get("actor" if kind == "DICE_ROLLED" else "payload")
        if isinstance(turn, int) and isinstance(source, dict) and isinstance(source.get("player_id"), str):
            owners.setdefault(turn, source["player_id"])
    return owners


def _build_summary_from_logs(
    *,
    run_id: str,
    events: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    players_payload: dict[str, Any],
    board_spec: dict[str, Any],
) -> dict[str, Any]:
    holdings = Holdings(board_spec)
    player_name_by_id = _collect_player_names(decisions, players_payload)
    player_ids = sorted(set(player_name_by_id) | set(log_player_ids(events, decisions, actions)))

    cash_by_player = {player_id: DEFAULT_STARTING_CASH for player_id in player_ids}
    bankrupt_by_player = {player_id: False for player_id in player_ids}
    turns_played_by_player = Counter(turn_owners(events).values())

    pending_purchases: dict[str, list[dict[str, Any]]] = {player_id: [] for player_id in player_ids}
    acquisition_timeline: list[dict[str, Any]] = []

    winner_id = None
    stop_reason = None
    turn_count = 0

    for event in events:
        event_type = str(event.get("type") or "")
        payload = event.get("payload", {})
        holdings.observe(event_type, payload)
        turn_index = int(event.get("turn_index", 0))
        if turn_index > turn_count:
            turn_count = turn_index

        if event_type == "CASH_CHANGED":
            player_id = payload.get("player_id")
            delta = payload.get("delta")
            reason = payload.get("reason")
            if isinstance(player_id, str) and isinstance(delta, int):
                cash_by_player.setdefault(player_id, DEFAULT_STARTING_CASH)
                cash_by_player[player_id] += delta
            if isinstance(player_id, str) and reason == "BANKRUPTCY":
                bankrupt_by_player[player_id] = True
            if isinstance(player_id, str) and reason in {"buy_property", "auction_bid"}:
                queue = pending_purchases.get(player_id, [])
                if queue:
                    purchase = queue.pop(0)
                    space_index = purchase["space_index"]
                    method = "BUY" if reason == "buy_property" else "AUCTION"
                    acquisition_timeline.append(
                        {
                            "turn_index": purchase["turn_index"],
                            "player_id": player_id,
                            "space_key": holdings.space_key(space_index),
                            "method": method,
                        }
                    )
            continue

        if event_type == "PROPERTY_PURCHASED":
            player_id = payload.get("player_id")
            space_index = payload.get("space_index")
            price = payload.get("price")
            if isinstance(space_index, int) and isinstance(player_id, str) and isinstance(price, int) and price > 0:
                pending_purchases.setdefault(player_id, []).append({"space_index": space_index, "turn_index": turn_index})
            continue

        if event_type == "PROPERTY_TRANSFERRED":
            player_id = payload.get("to_player_id")
            space_index = payload.get("space_index")
            if isinstance(player_id, str) and isinstance(space_index, int):
                acquisition_timeline.append({
                    "turn_index": turn_index,
                    "player_id": player_id,
                    "space_key": holdings.space_key(space_index),
                    "method": "TRADE",
                })
            continue

        if event_type == "GAME_ENDED":
            winner_id = payload.get("winner_player_id")
            stop_reason = payload.get("reason")

    players_summary: dict[str, Any] = {}
    for player_id in player_ids:
        cash = cash_by_player.get(player_id, DEFAULT_STARTING_CASH)
        owned = holdings.owned(player_id)
        property_value = sum(deed.price for deed in owned)
        building_value = sum(deed.building_value for deed in owned)
        mortgage_value = sum(deed.mortgage_liability for deed in owned)
        net_worth = cash + property_value + building_value - mortgage_value
        players_summary[player_id] = {
            "name": player_name_by_id.get(player_id),
            "cash": cash,
            "net_worth_estimate": net_worth,
            "property_value_estimate": property_value,
            "building_value_estimate": building_value,
            "mortgage_liability_estimate": mortgage_value,
            "bankrupt": bankrupt_by_player.get(player_id, False),
            "turns_played": turns_played_by_player.get(player_id, 0),
        }

    return {
        "run_id": run_id,
        "winner_player_id": winner_id,
        "turn_count": turn_count,
        "reason": stop_reason,
        "players": players_summary,
        "decision_stats": _build_decision_stats(decisions),
        "property_acquisition_timeline": acquisition_timeline,
    }


def _build_decision_stats(decisions: list[dict[str, Any]]) -> dict[str, Any]:
    resolved = [entry for entry in decisions if entry.get("phase") == "decision_resolved"]
    latencies = [entry["latency_ms"] for entry in resolved if isinstance(entry.get("latency_ms"), int)]
    return {
        "total_decisions": len(resolved),
        "invalid_attempts": sum(
            1 for entry in resolved for attempt in _list(entry.get("attempts"))
            if isinstance(attempt, dict) and attempt.get("validation_errors")
        ),
        "fallbacks": sum(1 for entry in resolved if entry.get("fallback_used")),
        "avg_latency_ms": int(sum(latencies) / len(latencies)) if latencies else None,
        "median_latency_ms": int(median(latencies)) if latencies else None,
    }


def _collect_player_names(decisions: list[dict[str, Any]], players_payload: dict[str, Any]) -> dict[str, str | None]:
    names = {
        entry["player_id"]: entry.get("name")
        for entry in _list(players_payload.get("players"))
        if isinstance(entry, dict) and isinstance(entry.get("player_id"), str)
    }
    for entry in decisions:
        player_id = entry.get("player_id")
        player_name = entry.get("player_name")
        if isinstance(player_id, str) and isinstance(player_name, str):
            names[player_id] = player_name
    return names


def log_player_ids(
    events: list[dict[str, Any]], decisions: list[dict[str, Any]], actions: list[dict[str, Any]],
) -> list[str]:
    ids: dict[str, None] = {}
    for rows in (events, decisions, actions):
        for entry in rows:
            for key in ("player_id", "actor_player_id", "from_player_id", "to_player_id"):
                value = entry.get(key)
                if isinstance(value, str):
                    ids[value] = None
            actor = entry.get("actor")
            if isinstance(actor, dict) and isinstance(actor.get("player_id"), str):
                ids[actor["player_id"]] = None
            payload = entry.get("payload")
            if isinstance(payload, dict):
                for key in ("player_id", "from_player_id", "to_player_id", "winner_player_id",
                            "initiator_player_id", "counterparty_player_id", "bidder_player_id"):
                    value = payload.get(key)
                    if isinstance(value, str):
                        ids[value] = None
    return list(ids)


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []
