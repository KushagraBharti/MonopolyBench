from __future__ import annotations

import asyncio
import json

from monopoly_arena.baselines import BASELINE_IDS, choose_baseline_action
from monopoly_arena.decision_resolver import validate_decision_action
from monopoly_arena.llm_runner import LlmRunner
from monopoly_arena.paths import resolve_repo_root
from monopoly_arena.player_config import build_single_player_config
from monopoly_engine import canonical_event_lines, replay_actions


def _example(name: str) -> dict:
    path = resolve_repo_root() / "contracts" / "examples" / name
    return json.loads(path.read_text(encoding="utf-8"))


def _micro_scenario(scenario_id: str) -> dict:
    path = resolve_repo_root() / "contracts" / "micro" / "scenarios" / f"{scenario_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _legal_moves(decision: dict) -> dict:
    moves = {name: choose_baseline_action(decision, name) for name in BASELINE_IDS}
    for name, action in moves.items():
        assert action["public_message"] == ""
        assert name in action["private_thought"]
        assert validate_decision_action(decision, action) == []
    assert choose_baseline_action(decision, "random_legal") == moves["random_legal"]
    return moves


def test_baselines_return_valid_actions_for_representative_decisions() -> None:
    for menu in ("post_turn", "liquidation", "jail"):
        _legal_moves(_example(f"decision.{menu}.example.json"))
    for scenario in ("buy-or-auction-vermont-light-blue-tempo-01", "trade-propose-water-works-for-new-york-01"):
        _legal_moves(_micro_scenario(scenario)["decision_point"])


def test_named_baselines_have_distinct_auction_behavior() -> None:
    moves = _legal_moves(_example("decision.auction.example.json"))
    conservative, aggressive = moves["cash_conservative"], moves["auction_aggressive"]
    assert conservative["action"] == aggressive["action"] == "bid_auction"
    assert aggressive["args"]["bid_amount"] > conservative["args"]["bid_amount"]


def test_no_trade_baseline_rejects_trade_response() -> None:
    decision = _micro_scenario("trade-response-reject-leader-red-05")["decision_point"]
    assert _legal_moves(decision)["no_trade"]["action"] == "reject_trade"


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
