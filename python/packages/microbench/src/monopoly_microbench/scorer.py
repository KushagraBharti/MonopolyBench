from __future__ import annotations

from typing import Any
from monopoly_arena.fixture_validation import validate_fixture_action
from monopoly_arena.trade_offer import current_offer_author
from monopoly_engine.board import HOUSE_COST_BY_GROUP, SPACE_INDEX_BY_KEY, normalize_space_key


def score_action(
    scenario: dict[str, Any],
    action: dict[str, Any],
    *,
    fallback_used: bool = False,
) -> dict[str, Any]:
    legality_errors = validate_fixture_action(scenario["decision_point"], action)
    if fallback_used or legality_errors:
        return {
            "total": 0.0,
            "label": "invalid",
            "legality_errors": legality_errors,
            "breakdown": [
                {
                    "criterion_id": "fallback",
                    "points": 0.0,
                    "max_points": 1.0,
                    "passed": False,
                    "message": "Fallback outcomes score invalid for benchmark ranking.",
                }
            ],
        }
    breakdown: list[dict[str, Any]] = []
    total = 0.0
    possible = 0.0
    communication: list[dict[str, Any]] = []
    for criterion in scenario["evaluation"]["rubric"]:
        if criterion["type"] in {"private_thought_mentions", "public_message_nonempty"}:
            communication.append({"criterion_id": criterion["criterion_id"],
                                  "passed": _criterion_passes(scenario, action, criterion)})
            continue
        max_points = float(criterion["max_points"])
        possible += max_points
        passed = _criterion_passes(scenario, action, criterion)
        points = max_points if passed else 0.0
        total += points
        breakdown.append(
            {
                "criterion_id": criterion["criterion_id"],
                "points": round(points, 6),
                "max_points": max_points,
                "passed": passed,
                "message": criterion["description"] if passed else f"Did not satisfy: {criterion['description']}",
            }
        )
    normalized = 0.0 if possible <= 0 else round(total / possible, 6)
    label = "preferred" if normalized >= 0.8 else "acceptable" if normalized >= 0.5 else "bad"
    return {"total": normalized, "label": label, "breakdown": breakdown,
            "communication": communication, "scoring_version": "action_only_v2",
            "interpretation": "single_fixture_action_quality_not_realized_game_outcome"}


def _criterion_passes(scenario: dict[str, Any], action: dict[str, Any], criterion: dict[str, Any]) -> bool:
    kind = criterion["type"]
    params = criterion.get("params", {})
    args = action.get("args", {})
    if kind == "action_name_is":
        return action.get("action") == params.get("action")
    if kind == "action_name_in":
        return action.get("action") in set(params.get("actions", []))
    if kind == "arg_equals":
        if params.get("key") == "space_key":
            return normalize_space_key(args.get("space_key", "")) == normalize_space_key(params["value"])
        return args.get(params.get("key")) == params.get("value")
    if kind == "arg_in_range":
        value = args.get(params.get("key"))
        return isinstance(value, (int, float)) and float(params.get("min", value)) <= value <= float(params.get("max", value))
    if kind in {"bid_at_least", "bid_at_most", "bid_between"}:
        bid = args.get("bid_amount")
        if not isinstance(bid, int):
            return False
        if kind == "bid_at_least":
            return bid >= int(params["min"])
        if kind == "bid_at_most":
            return bid <= int(params["max"])
        return int(params["min"]) <= bid <= int(params["max"])
    if kind == "trade_target_is":
        return args.get("to_player_id") == params.get("player_id")
    if kind in {"trade_offer_contains_property", "trade_request_contains_property"}:
        side = "offer" if kind == "trade_offer_contains_property" else "request"
        properties = _trade_bundle(args, side).get("properties", [])
        return normalize_space_key(params["space_key"]) in map(normalize_space_key, properties)
    if kind == "trade_offer_cash_between":
        cash = _trade_bundle(args, "offer").get("cash")
        return isinstance(cash, int) and int(params["min"]) <= cash <= int(params["max"])
    if kind == "trade_request_cash_between":
        cash = _trade_bundle(args, "request").get("cash")
        return isinstance(cash, int) and int(params["min"]) <= cash <= int(params["max"])
    if kind == "trade_completes_focal_monopoly":
        # A proposal is not an executed transfer. This legacy rubric cannot
        # establish realized monopoly completion from a requested property.
        return False
    if kind == "builds_on_group":
        keys = {normalize_space_key(key) for key in params.get("space_keys", [])}
        return any(normalize_space_key(entry["space_key"]) in keys for entry in args.get("build_plan", []))
    if kind == "build_count_between":
        count = sum(int(entry.get("count", 0)) for entry in args.get("build_plan", []))
        return int(params["min"]) <= count <= int(params["max"])
    if kind == "mortgages_space":
        return normalize_space_key(args.get("space_key", "")) == normalize_space_key(params["space_key"])
    if kind == "uses_jail_card":
        return action.get("action") == "use_get_out_of_jail_card"
    if kind == "keeps_cash_above":
        return _cash_after_action(scenario, action) >= int(params["min_cash"])
    if kind == "private_thought_mentions":
        thought = str(action.get("private_thought", "")).lower()
        return any(str(term).lower() in thought for term in params.get("terms", []))
    if kind == "public_message_nonempty":
        return bool(str(action.get("public_message", "")).strip())
    return False


def _trade_bundle(args: dict[str, Any], key: str) -> dict[str, Any]:
    bundle = args.get(key)
    return bundle if isinstance(bundle, dict) else {}


def _cash_after_action(scenario: dict[str, Any], action: dict[str, Any]) -> int:
    state = scenario["decision_point"]["state"]
    player_id = scenario["focal_player_id"]
    actor = next(player for player in state["players"] if player["player_id"] == player_id)
    cash = int(actor["cash"])
    args = action.get("args", {})
    name = action["action"]
    if name == "buy_property":
        return cash - int(state["board"][actor["position"]]["price"])
    if name == "bid_auction":
        return cash - int(args["bid_amount"])
    if name == "pay_jail_fine":
        return cash - 50

    def space_for(key: str) -> dict[str, Any]:
        return state["board"][SPACE_INDEX_BY_KEY[normalize_space_key(key)]]

    if name in {"mortgage_property", "unmortgage_property"}:
        space = space_for(args["space_key"])
        mortgage = int(space["price"]) // 2
        cash += mortgage if name == "mortgage_property" else -(mortgage + (mortgage + 9) // 10)
    if name in {"build_houses_or_hotel", "sell_houses_or_hotel"}:
        selling = name == "sell_houses_or_hotel"
        for entry in args["sell_plan" if selling else "build_plan"]:
            space = space_for(entry["space_key"])
            cost = HOUSE_COST_BY_GROUP[space["group"]] * entry["count"]
            cash += cost // 2 if selling else -cost
    if name == "accept_trade":
        offer = state["trade"]["current_offer"]
        author = current_offer_author(state["trade"])
        give, receive = (offer["offer"], offer["request"]) if author == player_id else (offer["request"], offer["offer"])
        cash += receive["cash"] - give["cash"]
        for key in receive["properties"]:
            space = space_for(key)
            if space["mortgaged"]:
                cash -= ((int(space["price"]) // 2) + 9) // 10
    return cash
