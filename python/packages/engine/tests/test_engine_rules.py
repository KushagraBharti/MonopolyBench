from __future__ import annotations

import pytest

from monopoly_engine import Engine, canonical_event_lines
from monopoly_engine.replay import replay_into

from .utils import action, choose_action, make_engine


def test_headless_run_200_turns() -> None:
    game = make_engine(seed=99, seats=3, max_turns=200, start_ts_ms=50, ts_step_ms=3)
    assert game.get_snapshot()["run_id"] == "test"
    events = []
    actions = []
    automatic_turn = False
    for _ in range(1000):
        if game.is_game_over():
            break
        _, new, decision, _ = game.advance_until_decision()
        events.extend(new)
        if decision is None:
            if actions and not game.is_game_over():
                automatic_turn = True
            continue
        move = choose_action(decision)
        actions.append({"decision_id": decision["decision_id"], "action": move})
        _, emitted, _, _ = game.apply_action(move)
        events.extend(emitted)

    assert game.is_game_over() and automatic_turn
    assert game.state.turn_index == 200
    assert events[0]["type"] == "GAME_STARTED" and events[-1]["type"] == "GAME_ENDED"
    player_ids = {player.player_id for player in game.state.players}
    for player in game.state.players:
        assert isinstance(player.cash, int) and 0 <= player.position < 40
    assert all(space.owner_id is None or space.owner_id in player_ids for space in game.state.board)
    assert {event["payload"]["deck_type"] for event in events if event["type"] == "CARD_DRAWN"} == {
        "CHANCE", "COMMUNITY_CHEST",
    }
    turn = -1
    open_turn = rolled = False
    for seq, event in enumerate(events):
        assert event["seq"] == seq and event["ts_ms"] == 50 + 3 * seq
        if event["type"] == "TURN_STARTED":
            assert not open_turn
            turn += 1
            open_turn, rolled = True, False
        if open_turn:
            assert event["turn_index"] == turn
        if event["type"] == "DICE_ROLLED":
            assert open_turn
            rolled = True
        if event["type"] == "PLAYER_MOVED":
            assert open_turn and rolled
        if event["type"] == "TURN_ENDED":
            assert open_turn and rolled
            open_turn = False
    assert not open_turn and turn == 199

    replica = make_engine(seed=99, seats=3, max_turns=200, start_ts_ms=50, ts_step_ms=3)
    replayed = replay_into(replica, actions)
    assert canonical_event_lines(events) == canonical_event_lines(replayed)
    assert replica.get_snapshot() == game.get_snapshot()
    assert replica._chance_deck == game._chance_deck
    assert replica._community_chest_deck == game._community_chest_deck


def test_buy_decision_and_purchase() -> None:
    engine = make_engine(seed=123, max_turns=5)
    engine.state.players[0].position = 10
    engine._rng.roll_dice = lambda: (1, 3)
    target_index = 14

    _, events, decision, _ = engine.advance_until_decision(max_steps=1)
    assert events
    assert decision is not None
    assert decision["decision_type"] == "BUY_OR_AUCTION_DECISION"
    assert engine.state.phase == "AWAITING_DECISION"
    assert any(event["type"] == "LLM_DECISION_REQUESTED" for event in events)
    assert all(event["type"] != "TURN_ENDED" for event in events)
    legal_actions = {entry["action"] for entry in decision["legal_actions"]}
    assert "buy_property" in legal_actions

    cash_before = engine.state.players[0].cash
    price = engine.state.board[target_index].price or 0
    move = action(decision, "buy_property")
    before = engine.get_snapshot()
    with pytest.raises(ValueError, match="not legal"):
        engine.apply_action({**move, "action": "end_turn"})
    assert engine.get_snapshot() == before
    _, action_events, _, _ = engine.apply_action(move)
    after = engine.get_snapshot()
    with pytest.raises(ValueError, match="Decision id already applied"):
        engine.apply_action(move)
    assert engine.get_snapshot() == after
    assert engine.state.board[target_index].owner_id == "p1"
    assert engine.state.players[0].cash == cash_before - price
    assert any(event["type"] == "PROPERTY_PURCHASED" for event in action_events)
    assert any(
        event["type"] == "CASH_CHANGED" and event["payload"]["reason"] == "buy_property"
        for event in action_events
    )


def test_only_the_unmortgaged_deed_collects_double_rent() -> None:
    engine = make_engine()
    payer, owner = engine.state.players
    payer.position = 37
    rolls = iter([(2, 2), (1, 1)])
    engine._rng.roll_dice = lambda: next(rolls)
    deed = engine.state.board[1]
    deed.owner_id = owner.player_id
    assert engine._calculate_rent(deed, owner, 4) == 2
    engine.state.board[3].owner_id = owner.player_id
    assert engine._calculate_rent(deed, owner, 4) == 4
    engine.state.board[3].mortgaged = True

    _, events, decision, _ = engine.advance_until_decision(max_steps=1)
    assert decision["decision_type"] == "POST_TURN_ACTION_DECISION"
    assert [e["payload"]["amount"] for e in events if e["type"] == "RENT_PAID"] == [4]
    assert payer.cash == 1500 + 200 - 4 and owner.cash == 1500 + 4

    engine.apply_action(action(decision, "end_turn"))
    _, events, decision, _ = engine.advance_until_decision()
    assert decision["player_id"] == payer.player_id and payer.position == 3
    assert all(e["type"] != "RENT_PAID" for e in events)
    assert payer.cash == 1696 and owner.cash == 1504


def test_bankruptcy_on_rent_transfers_assets() -> None:
    engine = make_engine(seed=123, max_turns=3)
    engine.state.players[0].position = 10
    engine._rng.roll_dice = lambda: (1, 3)
    engine.state.players[0].cash = 5
    engine.state.board[1].owner_id = "p1"
    engine.state.board[1].mortgaged = True
    rent_index = 14
    engine.state.board[rent_index].owner_id = "p2"
    cash_p2 = engine.state.players[1].cash

    _, _, decision, _ = engine.advance_until_decision(max_steps=1)
    assert decision is not None
    assert decision["decision_type"] == "LIQUIDATION_DECISION"

    move = action(decision, "declare_bankruptcy")
    _, action_events, _, _ = engine.apply_action(move)

    assert any(event["type"] == "CASH_CHANGED" for event in action_events)
    assert engine.state.players[0].bankrupt is True
    assert engine.state.players[0].bankrupt_to == "p2"
    assert engine.state.players[0].cash == 0
    assert engine.state.players[1].cash == cash_p2 + 5
    assert engine.state.board[1].owner_id == "p2"
    assert engine.state.active_player_id == "p2"


def test_go_to_jail_charges_only_the_third_failed_roll_and_reuses_it() -> None:
    engine = make_engine()
    player, other = engine.state.players
    player.position, player.cash = 28, 200
    other.position = 1
    # Land on Go to Jail. The other seat visits tax, jail and Free Parking between attempts.
    rolls = iter([(1, 1), (1, 2), (1, 2), (1, 5), (1, 2), (4, 6), (1, 2)])
    engine._rng.roll_dice = lambda: next(rolls)
    _, events, decision, _ = engine.advance_until_decision()
    assert decision is None and player.in_jail and player.position == 10 and player.doubles_count == 0
    assert any(e["type"] == "SENT_TO_JAIL" and e["payload"]["reason"] == "GO_TO_JAIL" for e in events)

    for attempt in range(1, 4):
        _, _, post, _ = engine.advance_until_decision()
        assert post["player_id"] == other.player_id
        engine.apply_action(action(post, "end_turn"))
        _, _, jail, _ = engine.advance_until_decision()
        assert jail["decision_type"] == "JAIL_DECISION" and jail["player_id"] == player.player_id
        _, events, decision, _ = engine.apply_action(action(jail, "roll_for_doubles"))
        if attempt < 3:
            assert decision is None and player.in_jail and player.jail_turns == attempt
            assert player.cash == 200 and player.position == 10
            assert events[-1]["type"] == "TURN_ENDED"
            assert all(e["type"] != "PLAYER_MOVED" for e in events)

    assert not player.in_jail and player.jail_turns == 0
    assert player.cash == 150 and player.position == 13
    assert decision["decision_type"] == "BUY_OR_AUCTION_DECISION"
    assert sum(e["type"] == "DICE_ROLLED" for e in events) == 1


def test_turn_limit_winner_uses_net_worth_not_cash() -> None:
    players = [
        {"player_id": "cash-rich", "name": "Cash Rich"},
        {"player_id": "asset-rich", "name": "Asset Rich"},
    ]
    engine = Engine(seed=1, players=players, run_id="run-net-worth-winner", max_turns=0, ts_step_ms=1)
    cash_rich = engine.state.players[0]
    asset_rich = engine.state.players[1]
    cash_rich.cash = 1350
    asset_rich.cash = 1200
    engine.state.board[1].owner_id = "asset-rich"
    engine.state.board[1].houses = 2
    engine.state.board[3].owner_id = "asset-rich"

    _, events, _, _ = engine.advance_until_decision(max_steps=1)
    game_ended = next(event for event in events if event["type"] == "GAME_ENDED")

    assert game_ended["payload"]["winner_player_id"] == "asset-rich"
