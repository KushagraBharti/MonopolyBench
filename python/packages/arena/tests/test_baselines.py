from __future__ import annotations

import asyncio
import json

from monopoly_arena.baselines import BASELINE_IDS, choose_baseline_action
from monopoly_arena.decision_resolver import validate_decision_action
from monopoly_arena.llm_runner import LlmRunner
from monopoly_arena.micro_scenarios import load_micro_scenario
from monopoly_arena.paths import resolve_repo_root
from monopoly_arena.player_config import build_single_player_config
from monopoly_engine import canonical_event_lines, replay_actions


def _example(name: str) -> dict:
    return json.loads((resolve_repo_root() / "contracts" / "examples" / f"decision.{name}.example.json").read_bytes())


def _legal_moves(decision: dict) -> dict:
    moves = {name: choose_baseline_action(decision, name) for name in BASELINE_IDS}
    for name, action in moves.items():
        assert action["public_message"] == ""
        assert name in action["private_thought"]
        assert validate_decision_action(decision, action) == []
    assert choose_baseline_action(decision, "random_legal") == moves["random_legal"]
    return moves


def test_baseline_policy_choices_are_legal_and_reproducible() -> None:
    for menu in ("post_turn", "liquidation", "jail"):
        _legal_moves(_example(menu))
    for scenario in ("buy-or-auction-vermont-light-blue-tempo-01", "trade-propose-water-works-for-new-york-01"):
        _legal_moves(load_micro_scenario(scenario)["decision_point"])
    trade = load_micro_scenario("trade-response-reject-leader-red-05")["decision_point"]
    assert _legal_moves(trade)["no_trade"]["action"] == "reject_trade"
    bids = _legal_moves(_example("auction"))
    assert bids["auction_aggressive"]["args"]["bid_amount"] > bids["cash_conservative"]["args"]["bid_amount"]


def test_baseline_runner_replays_auctions_and_mortgages_without_a_provider() -> None:
    seed, run_id, turns = 7, "smoke", 5
    players = [build_single_player_config(player_id=f"p{i}", name=f"P{i}", openrouter_model_id="baseline/random_legal")
               for i in range(4)]
    runner = LlmRunner(
        seed=seed, run_id=run_id, max_turns=turns, players=players, openrouter=None, event_delay_s=0,
        baseline_strategies={p.player_id: "random_legal" for p in players},
    )
    events, decisions = [], []

    async def on_event(entry):
        events.append(entry)

    async def on_decision(entry):
        decisions.append(entry)

    asyncio.run(runner.run(on_decision=on_decision, on_event=on_event))
    assert events[-1]["type"] == "GAME_ENDED" and events[-1]["turn_index"] == turns
    actions = []
    for start, end in zip(decisions[::2], decisions[1::2], strict=True):
        assert (start["phase"], end["phase"]) == ("decision_started", "decision_resolved")
        assert start["decision_id"] == end["decision_id"]
        assert start["automated"] and start["prompt_messages"] == []
        assert end["sequence_meta"]["actor_type"] == "baseline" and end["attempts"] == []
        actions.append(end["final_action"])
    assert {"bid_auction", "drop_out", "mortgage_property", "unmortgage_property"} <= {a["action"] for a in actions}
    replay = replay_actions(seed=seed, run_id=run_id, max_turns=turns, actions=actions,
                            players=[{"player_id": p.player_id, "name": p.name} for p in players])
    assert canonical_event_lines(replay) == canonical_event_lines(events)
