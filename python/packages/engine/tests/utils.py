from __future__ import annotations

from typing import Any

from monopoly_engine import Engine


def make_engine(*, seed: int = 5, seats: int = 2, **settings: Any) -> Engine:
    players = [{"player_id": f"p{i}", "name": f"P{i}"} for i in range(1, seats + 1)]
    return Engine(seed=seed, players=players, run_id="test", **settings)


def action(decision: dict[str, Any], name: str, **args: Any) -> dict[str, Any]:
    return {"schema_version": "v1", "decision_id": decision["decision_id"], "action": name, "args": args}


def choose_action(decision: dict[str, Any]) -> dict[str, Any]:
    # Buy when affordable, leave auctions, and take no optional post-turn actions.
    names = {entry["action"] for entry in decision["legal_actions"]}
    for name in ("buy_property", "start_auction", "drop_out", "end_turn", "pay_jail_fine",
                 "roll_for_doubles", "declare_bankruptcy"):
        if name in names:
            return action(decision, name)
    raise AssertionError(f"No scripted action for {decision['decision_type']}: {names}")


def begin_post_turn(engine: Engine) -> dict[str, Any]:
    """Land on Free Parking to open a real post-turn menu with the prepared assets."""
    engine.state.players[0].position = 17
    engine._rng.roll_dice = lambda: (1, 2)
    _, _, decision, _ = engine.advance_until_decision()
    assert decision is not None and decision["decision_type"] == "POST_TURN_ACTION_DECISION"
    return decision
