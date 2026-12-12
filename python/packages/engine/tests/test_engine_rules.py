from __future__ import annotations

import pytest

from monopoly_engine import Engine, canonical_event_lines, replay_actions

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

    players = [{"player_id": player.player_id, "name": player.name} for player in game.state.players]
    replayed = replay_actions(seed=99, players=players, run_id="test", actions=actions,
                              max_turns=200, start_ts_ms=50, ts_step_ms=3)
    assert canonical_event_lines(events) == canonical_event_lines(replayed)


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


def test_rent_payment() -> None:
    engine = make_engine(seed=123, max_turns=3)
    engine.state.players[0].position = 10
    engine._rng.roll_dice = lambda: (1, 3)
    rent_index = 14
    engine.state.board[rent_index].owner_id = "p2"

    cash_p1 = engine.state.players[0].cash
    cash_p2 = engine.state.players[1].cash

    _, events, decision, _ = engine.advance_until_decision(max_steps=1)
    assert decision is not None
    assert decision["decision_type"] == "POST_TURN_ACTION_DECISION"
    rent_event = next(event for event in events if event["type"] == "RENT_PAID")
    assert rent_event["payload"]["amount"] == 12
    assert engine.state.players[0].cash == cash_p1 - 12
    assert engine.state.players[1].cash == cash_p2 + 12


def test_monopoly_doubles_base_rent() -> None:
    engine = make_engine(seed=123, max_turns=3)
    engine.state.players[0].position = 37
    engine._rng.roll_dice = lambda: (1, 3)
    engine.state.board[1].owner_id = "p2"
    engine.state.board[3].owner_id = "p2"

    _, events, decision, _ = engine.advance_until_decision(max_steps=1)
    assert decision is not None
    assert decision["decision_type"] == "POST_TURN_ACTION_DECISION"
    rent_event = next(event for event in events if event["type"] == "RENT_PAID")
    assert rent_event["payload"]["amount"] == 4
    engine.state.board[3].mortgaged = True
    assert engine._calculate_rent(engine.state.board[1], engine.state.players[1], 4) == 4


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


def test_go_to_jail_moves_player() -> None:
    engine = make_engine(seed=42, max_turns=3)
    player = engine.state.players[0]
    player.position = 28
    engine._rng.roll_dice = lambda: (1, 1)

    _, events, decision, _ = engine.advance_until_decision(max_steps=1)

    assert decision is None
    assert player.in_jail is True
    assert player.position == engine._jail_index
    assert player.doubles_count == 0
    assert any(
        event["type"] == "SENT_TO_JAIL" and event["payload"]["reason"] == "GO_TO_JAIL"
        for event in events
    )


def test_three_doubles_sends_player_to_jail() -> None:
    engine = make_engine(seed=7, max_turns=3)
    player = engine.state.players[0]
    player.position = 4
    player.doubles_count = 2
    engine._rng.roll_dice = lambda: (3, 3)

    _, events, decision, _ = engine.advance_until_decision(max_steps=1)

    assert decision is None
    assert player.in_jail is True
    assert player.position == engine._jail_index
    assert any(
        event["type"] == "SENT_TO_JAIL" and event["payload"]["reason"] == "THREE_DOUBLES"
        for event in events
    )


def test_jail_roll_fails_ends_turn() -> None:
    engine = make_engine(seed=11, max_turns=4)
    player = engine.state.players[0]
    player.in_jail = True
    player.position = engine._jail_index
    engine._rng.roll_dice = lambda: (1, 2)

    _, _, decision, _ = engine.advance_until_decision(max_steps=1)
    assert decision is not None
    assert decision["decision_type"] == "JAIL_DECISION"

    move = action(decision, "roll_for_doubles")
    _, action_events, new_decision, _ = engine.apply_action(move)

    assert new_decision is None
    assert player.in_jail is True
    assert player.position == engine._jail_index
    assert player.jail_turns == 1
    assert any(event["type"] == "TURN_ENDED" for event in action_events)
    assert all(event["type"] != "PLAYER_MOVED" for event in action_events)


def test_jail_roll_success_leaves_jail() -> None:
    engine = make_engine(seed=13, max_turns=4)
    player = engine.state.players[0]
    player.in_jail = True
    player.position = engine._jail_index
    engine.state.board[14].owner_id = "p1"
    engine._rng.roll_dice = lambda: (2, 2)

    _, _, decision, _ = engine.advance_until_decision(max_steps=1)
    assert decision is not None
    assert decision["decision_type"] == "JAIL_DECISION"

    move = action(decision, "roll_for_doubles")
    _, action_events, new_decision, _ = engine.apply_action(move)

    assert new_decision is not None
    assert new_decision["decision_type"] == "POST_TURN_ACTION_DECISION"
    assert player.in_jail is False
    assert player.position == 14
    assert player.jail_turns == 0
    assert any(event["type"] == "PLAYER_MOVED" for event in action_events)
    engine.apply_action(action(new_decision, "end_turn"))
    assert engine.state.active_player_id == "p2"


def test_pay_jail_fine_leaves_jail() -> None:
    engine = make_engine(seed=17, max_turns=4)
    player = engine.state.players[0]
    player.in_jail = True
    player.position = engine._jail_index
    engine.state.board[13].owner_id = "p1"
    engine._rng.roll_dice = lambda: (1, 2)
    cash_before = player.cash

    _, _, decision, _ = engine.advance_until_decision(max_steps=1)
    assert decision is not None
    assert decision["decision_type"] == "JAIL_DECISION"

    move = action(decision, "pay_jail_fine")
    _, action_events, new_decision, _ = engine.apply_action(move)

    assert new_decision is not None
    assert new_decision["decision_type"] == "POST_TURN_ACTION_DECISION"
    assert player.in_jail is False
    assert player.position == engine._jail_index + 3
    assert player.cash == cash_before - 50
    assert any(
        event["type"] == "CASH_CHANGED" and event["payload"]["reason"] == "JAIL_FINE"
        for event in action_events
    )


def test_third_failed_attempt_requires_fine() -> None:
    engine = make_engine(seed=23, max_turns=6)
    player = engine.state.players[0]
    player.in_jail = True
    player.jail_turns = 2
    player.position = engine._jail_index
    player.cash = 200
    engine.state.players[1].position = 7
    rolls = iter([(1, 2), (1, 2)])
    engine._rng.roll_dice = lambda: next(rolls)

    _, _, decision, _ = engine.advance_until_decision(max_steps=1)
    assert decision is not None
    move = action(decision, "roll_for_doubles")
    engine.apply_action(move)
    assert player.jail_turns == 0
    assert not player.in_jail
    assert player.cash == 150
    assert player.position == 13
    assert next(rolls) == (1, 2)  # movement did not consume a second roll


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
