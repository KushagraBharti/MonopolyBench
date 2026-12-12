from __future__ import annotations

import hashlib
import json
import random
from typing import Any

from monopoly_engine.board import HOUSE_COST_BY_GROUP, normalize_space_key


BASELINE_RANDOM = "random_legal"
BASELINE_ALWAYS_BUY = "always_buy"
BASELINE_CASH_CONSERVATIVE = "cash_conservative"
BASELINE_NO_TRADE = "no_trade"
BASELINE_BUILDER = "builder"
BASELINE_AUCTION_AGGRESSIVE = "auction_aggressive"

BASELINE_IDS = {
    BASELINE_RANDOM,
    BASELINE_ALWAYS_BUY,
    BASELINE_CASH_CONSERVATIVE,
    BASELINE_NO_TRADE,
    BASELINE_BUILDER,
    BASELINE_AUCTION_AGGRESSIVE,
}


_PROPERTY_OPTIONS = {
    "mortgage_property": "mortgageable_space_indices",
    "unmortgage_property": "unmortgageable_space_indices",
    "build_houses_or_hotel": "buildable_space_indices",
    "sell_houses_or_hotel": "sellable_building_space_indices",
}
_CASH_RESERVE = {BASELINE_CASH_CONSERVATIVE: 300, BASELINE_NO_TRADE: 150}
_BID_MULTIPLIER = {
    BASELINE_ALWAYS_BUY: 1.0,
    BASELINE_AUCTION_AGGRESSIVE: 1.25,
    BASELINE_BUILDER: 0.9,
    BASELINE_CASH_CONSERVATIVE: 0.55,
    BASELINE_NO_TRADE: 0.7,
}


def _options(decision: dict[str, Any], phase: str) -> dict[str, Any]:
    context = decision.get(phase)
    options = context.get("options") if isinstance(context, dict) else None
    return options if isinstance(options, dict) else {}


def _player(decision: dict[str, Any]) -> dict[str, Any]:
    players = decision.get("state", {}).get("players", [])
    return next((p for p in players if isinstance(p, dict) and p.get("player_id") == decision.get("player_id")), {})


def _space(decision: dict[str, Any], index: int) -> dict[str, Any]:
    board = decision.get("state", {}).get("board", [])
    return next((s for s in board if isinstance(s, dict) and s.get("index") == index), {})


def _first_property(
    decision: dict[str, Any], action: str, keys: dict[int, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return arguments for the first offered deed and its board entry, preserving menu order."""
    option = _PROPERTY_OPTIONS[action]
    if keys is None:
        phase = "liquidation" if decision.get("decision_type") == "LIQUIDATION_DECISION" else "post_turn"
        indices = _options(decision, phase).get(option)
    else:
        indices = _options(decision, "post_turn").get(option) or _options(decision, "liquidation").get(option)
    if not indices:
        return {}, {}
    index = int(indices[0])
    space = _space(decision, index)
    if keys is None:
        if not space:
            return {}, {}
        key = normalize_space_key(str(space.get("name") or ""))
    else:
        key = keys.get(index, f"SPACE_{index}")
    if action in ("mortgage_property", "unmortgage_property"):
        return {"space_key": key}, space
    building = action == "build_houses_or_hotel"
    hotel = int(space.get("houses") or 0) >= 4 if building else space.get("hotel")
    item = {"space_key": key, "kind": "HOTEL" if hotel else "HOUSE", "count": 1}
    return {"build_plan" if building else "sell_plan": [item]}, space


def _empty_trade(target: str | None = None) -> dict[str, Any]:
    args: dict[str, Any] = {
        "offer": {"cash": 0, "properties": [], "get_out_of_jail_cards": 0},
        "request": {"cash": 0, "properties": [], "get_out_of_jail_cards": 0},
    }
    if target is not None:
        args["to_player_id"] = target
    return args


def _other_player(decision: dict[str, Any]) -> str | None:
    for player in decision.get("state", {}).get("players", []):
        if isinstance(player, dict) and player.get("player_id") != decision.get("player_id") and not player.get("bankrupt"):
            return player.get("player_id")
    return None


def _legal_actions(decision: dict[str, Any]) -> list[str]:
    return [entry["action"] for entry in decision.get("legal_actions", []) if entry.get("action")]


def _action(decision: dict[str, Any], name: str, args: dict[str, Any], baseline: str | None = None) -> dict[str, Any]:
    return {
        "schema_version": "v1",
        "decision_id": decision["decision_id"],
        "action": name,
        "args": args,
        "public_message": "",
        "private_thought": f"Deterministic baseline '{baseline}' selected {name}." if baseline else "fallback",
    }


def fallback_action(decision: dict[str, Any], keys: dict[int, str]) -> dict[str, Any]:
    """The resolver's fixed priority is separate from the benchmark opponents' strategies."""
    legal = _legal_actions(decision)
    kind = decision.get("decision_type")
    if not legal:
        return _action(decision, "NOOP", {"reason": "fallback"})
    if kind == "AUCTION_BID_DECISION":
        bid = _minimum_bid(decision)
        if "bid_auction" in legal and bid is not None and _cash(decision) >= bid:
            return _action(decision, "bid_auction", {"bid_amount": bid})
        return _action(decision, "drop_out" if "drop_out" in legal else legal[0], {})
    if kind == "TRADE_RESPONSE_DECISION":
        for name in ("reject_trade", "accept_trade", "counter_trade"):
            if name in legal:
                return _action(decision, name, _empty_trade() if name == "counter_trade" else {})
    if kind == "TRADE_PROPOSE_DECISION" and "propose_trade" in legal:
        target = _other_player(decision)
        if target:
            return _action(decision, "propose_trade", {"to_player_id": target, **_empty_trade()})

    for name in ("buy_property", "start_auction", "end_turn"):
        if name in legal:
            return _action(decision, name, {})
    if "declare_bankruptcy" in legal and "mortgage_property" not in legal and "sell_houses_or_hotel" not in legal:
        return _action(decision, "declare_bankruptcy", {})
    for name in ("mortgage_property", "unmortgage_property", "sell_houses_or_hotel", "build_houses_or_hotel"):
        if name in legal:
            args, _ = _first_property(decision, name, keys)
            if args:
                return _action(decision, name, args)
            if name == "mortgage_property" or (name == "sell_houses_or_hotel" and "declare_bankruptcy" in legal):
                return _action(decision, "declare_bankruptcy", {})
            return _action(decision, "end_turn", {})
    return _action(decision, legal[0], {})


def _cash(decision: dict[str, Any]) -> int:
    return int(_player(decision).get("cash") or 0)


def _minimum_bid(decision: dict[str, Any]) -> int | None:
    auction = decision.get("state", {}).get("auction")
    return int(auction.get("current_high_bid") or 0) + 1 if isinstance(auction, dict) else None


def _random_move(
    decision: dict[str, Any], legal: list[str], seed_material: dict[str, Any] | None,
) -> tuple[str, dict[str, Any]]:
    # Sampling order and the second draw for a bid are part of seeded replay.
    seed = {k: decision.get(k) for k in ("run_id", "turn_index", "decision_id", "player_id", "decision_type")}
    seed["legal_actions"] = legal
    payload = json.dumps({"decision": seed, "extra": seed_material or {}}, sort_keys=True, separators=(",", ":"))
    rng = random.Random(int.from_bytes(hashlib.sha256(payload.encode()).digest()[:8], "big"))
    candidates = []
    for name in legal:
        if name in ("propose_trade", "counter_trade"):
            continue
        args: dict[str, Any] = {}
        if name == "NOOP":
            args = {"reason": "baseline_noop"}
        elif name in _PROPERTY_OPTIONS:
            args, _ = _first_property(decision, name)
            if not args:
                continue
        elif name == "bid_auction":
            minimum = _minimum_bid(decision)
            if minimum is None or _cash(decision) < minimum:
                continue
            args = {"bid_amount": minimum}
        candidates.append((name, args))
    if not candidates:
        return _first_move(decision, rng.choice(legal))
    name, args = rng.choice(candidates)
    if name == "bid_auction":
        minimum = args["bid_amount"]
        cash = _cash(decision)
        if cash > minimum:
            args["bid_amount"] = min(cash, minimum + rng.randint(0, 25))
    return name, args


def _first_move(decision: dict[str, Any], name: str) -> tuple[str, dict[str, Any]]:
    if name in _PROPERTY_OPTIONS:
        args, _ = _first_property(decision, name)
        if args:
            return name, args
        if name in ("mortgage_property", "unmortgage_property"):
            return name, {"space_key": ""}
        return name, {"build_plan" if name == "build_houses_or_hotel" else "sell_plan": []}
    if name == "propose_trade":
        targets = _options(decision, "post_turn").get("can_trade_with")
        return name, _empty_trade(str(targets[0]) if targets else _other_player(decision) or "")
    if name == "counter_trade":
        return name, _empty_trade()
    if name == "bid_auction":
        return name, {"bid_amount": _minimum_bid(decision) or 0}
    return name, {"reason": "baseline_noop"} if name == "NOOP" else {}


def _auction_move(decision: dict[str, Any], legal: list[str], baseline: str) -> tuple[str, dict[str, Any]]:
    reserve = _CASH_RESERVE.get(baseline, 0)
    minimum = _minimum_bid(decision)
    if "bid_auction" in legal and minimum is not None:
        state = decision["state"]
        key = state["auction"].get("property_space_key")
        board = state.get("board", [])
        space: dict[str, Any] = next((s for s in board if isinstance(s, dict)
                                      and normalize_space_key(str(s.get("name") or "")) == key), {})
        price = int(space.get("price") or 100)
        cap = min(_cash(decision) - reserve, int(price * _BID_MULTIPLIER[baseline]))
        if minimum <= cap:
            return "bid_auction", {"bid_amount": cap}
    if "drop_out" in legal:
        return "drop_out", {}
    return _first_move(decision, legal[0])


def _jail_move(decision: dict[str, Any], legal: list[str], baseline: str) -> tuple[str, dict[str, Any]]:
    player = _player(decision)
    cash = int(player.get("cash") or 0)
    if baseline in (BASELINE_BUILDER, BASELINE_ALWAYS_BUY):
        if "use_get_out_of_jail_card" in legal:
            return "use_get_out_of_jail_card", {}
        if "pay_jail_fine" in legal and cash >= 250:
            return "pay_jail_fine", {}
    if int(player.get("jail_turns") or 0) >= 2 and "pay_jail_fine" in legal and cash >= 50:
        return "pay_jail_fine", {}
    if "roll_for_doubles" in legal:
        return "roll_for_doubles", {}
    return _first_move(decision, legal[0])


def _post_turn_move(decision: dict[str, Any], legal: list[str], baseline: str) -> tuple[str, dict[str, Any]]:
    if baseline == BASELINE_BUILDER and "build_houses_or_hotel" in legal:
        args, space = _first_property(decision, "build_houses_or_hotel")
        if args and _cash(decision) - HOUSE_COST_BY_GROUP.get(space.get("group", ""), 0) >= 150:
            return "build_houses_or_hotel", args
    if baseline == BASELINE_CASH_CONSERVATIVE and "unmortgage_property" in legal and _cash(decision) >= 800:
        args, _ = _first_property(decision, "unmortgage_property")
        if args:
            return "unmortgage_property", args
    if "end_turn" in legal:
        return "end_turn", {}
    return _first_move(decision, legal[0])


def _strategy_move(decision: dict[str, Any], legal: list[str], baseline: str) -> tuple[str, dict[str, Any]]:
    kind = decision.get("decision_type")
    if kind == "AUCTION_BID_DECISION":
        return _auction_move(decision, legal, baseline)
    if kind == "JAIL_DECISION":
        return _jail_move(decision, legal, baseline)
    if kind == "POST_TURN_ACTION_DECISION":
        return _post_turn_move(decision, legal, baseline)
    if kind == "TRADE_RESPONSE_DECISION":
        if "accept_trade" in legal and baseline in (BASELINE_ALWAYS_BUY, BASELINE_BUILDER):
            return "accept_trade", {}
        if "reject_trade" in legal:
            return "reject_trade", {}
        if "counter_trade" in legal:
            return "counter_trade", _empty_trade()
    elif kind == "TRADE_PROPOSE_DECISION":
        if "end_turn" in legal:
            return "end_turn", {}
        if "propose_trade" in legal and baseline not in (BASELINE_NO_TRADE, BASELINE_CASH_CONSERVATIVE):
            return _first_move(decision, "propose_trade")
    elif kind == "LIQUIDATION_DECISION":
        for name in ("mortgage_property", "sell_houses_or_hotel"):
            if name in legal:
                args, _ = _first_property(decision, name)
                if args:
                    return name, args
        if "declare_bankruptcy" in legal:
            return "declare_bankruptcy", {}
    else:
        if "buy_property" in legal:
            player = _player(decision)
            reserve = _CASH_RESERVE.get(baseline, 0)
            price = int(_space(decision, player.get("position", -1)).get("price") or 0)
            if 0 < price <= int(player.get("cash") or 0) - reserve:
                return "buy_property", {}
        if "start_auction" in legal:
            return "start_auction", {}
    return _first_move(decision, legal[0])


def choose_baseline_action(
    decision: dict[str, Any],
    baseline_id: str,
    *,
    seed_material: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if baseline_id not in BASELINE_IDS:
        raise ValueError(f"Unknown baseline_id '{baseline_id}'.")
    legal = _legal_actions(decision)
    if not legal:
        return _action(decision, "NOOP", {"reason": "no_legal_actions"}, baseline_id)
    if baseline_id == BASELINE_RANDOM:
        name, args = _random_move(decision, legal, seed_material)
    else:
        name, args = _strategy_move(decision, legal, baseline_id)
    return _action(decision, name, args, baseline_id)
