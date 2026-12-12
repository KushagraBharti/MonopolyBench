from __future__ import annotations

from typing import Any

from .utils import action, choose_action, make_engine


def test_seed_reproduces_decks_and_serialized_steps() -> None:
    engine_a = make_engine(seed=42, max_turns=3)
    engine_b = make_engine(seed=42, max_turns=3)

    assert engine_a._chance_deck == engine_b._chance_deck
    assert engine_a._community_chest_deck == engine_b._community_chest_deck
    while not engine_a.is_game_over():
        _, events, decision, snapshot = engine_a.advance_until_decision()
        assert engine_b.advance_until_decision()[1:] == (events, decision, snapshot)
        if decision:
            move = choose_action(decision)
            assert engine_a.apply_action(move)[1:] == engine_b.apply_action(move)[1:]
    assert engine_a.get_snapshot() == engine_b.get_snapshot()


def test_get_out_of_jail_card_removed_and_returned() -> None:
    engine = make_engine(seed=1)
    player = engine.state.players[0]
    engine._chance_deck = ["GET_OUT_OF_JAIL_FREE", "ADVANCE_TO_GO"]

    events: list[dict[str, Any]] = []
    engine._draw_card("CHANCE", player, events, turn_index=0, rolled_double=False)

    assert player.get_out_of_jail_cards == 1
    assert engine._chance_deck == ["ADVANCE_TO_GO"]

    engine.state.active_player_id = player.player_id
    player.in_jail = True
    player.position = engine._jail_index
    engine._rng.roll_dice = lambda: (1, 2)

    _, _, decision, _ = engine.advance_until_decision(max_steps=1)
    assert decision is not None
    legal_actions = {entry["action"] for entry in decision["legal_actions"]}
    assert "use_get_out_of_jail_card" in legal_actions

    engine.apply_action(action(decision, "use_get_out_of_jail_card"))

    assert player.get_out_of_jail_cards == 0
    assert engine._chance_deck[-1] == "GET_OUT_OF_JAIL_FREE"


def test_card_go_to_jail() -> None:
    engine = make_engine(seed=2)
    player = engine.state.players[0]
    engine._chance_deck = ["GO_TO_JAIL"]
    player.position = 7

    events: list[dict[str, Any]] = []
    engine._draw_card("CHANCE", player, events, turn_index=0, rolled_double=False)

    assert player.in_jail is True
    assert player.position == engine._jail_index
    assert any(
        event["type"] == "SENT_TO_JAIL" and event["payload"]["reason"] == "CHANCE_CARD"
        for event in events
    )
    assert engine._chance_deck == ["GO_TO_JAIL"]


def test_go_back_three_spaces_resolves_tax() -> None:
    engine = make_engine(seed=3)
    player = engine.state.players[0]
    engine._chance_deck = ["GO_BACK_3_SPACES"]
    player.position = 7
    cash_before = player.cash

    events: list[dict[str, Any]] = []
    engine._draw_card("CHANCE", player, events, turn_index=0, rolled_double=False)

    assert player.position == 4
    assert any(
        event["type"] == "CASH_CHANGED" and event["payload"]["reason"] == "TAX_INCOME"
        for event in events
    )
    assert player.cash == cash_before - 200


def test_card_nearest_utility_rolls_and_pays() -> None:
    engine = make_engine(seed=4)
    player = engine.state.players[0]
    owner = engine.state.players[1]
    engine._chance_deck = ["GO_TO_NEAREST_UTILITY"]
    player.position = 7
    engine.state.board[12].owner_id = owner.player_id
    engine._rng.roll_dice = lambda: (3, 4)

    cash_p1 = player.cash
    cash_p2 = owner.cash
    events: list[dict[str, Any]] = []
    engine._draw_card("CHANCE", player, events, turn_index=0, rolled_double=False)

    assert player.position == 12
    assert any(
        event["type"] == "DICE_ROLLED"
        and event["payload"].get("reason") == "CARD_UTILITY_RENT"
        for event in events
    )
    rent_event = next(event for event in events if event["type"] == "RENT_PAID")
    assert rent_event["payload"]["amount"] == 70
    assert player.cash == cash_p1 - 70
    assert owner.cash == cash_p2 + 70


def test_nearest_railroad_wraps_collects_go_and_doubles_rent_without_reroll() -> None:
    engine = make_engine()
    player, owner = engine.state.players
    engine.state.board[5].owner_id = engine.state.board[15].owner_id = owner.player_id
    player.position = 36
    engine._chance_deck = ["GO_TO_NEAREST_RAILROAD_B"]
    events = []
    engine._draw_card("CHANCE", player, events, turn_index=0, rolled_double=False)
    assert player.position == 5 and player.cash == 1600 and owner.cash == 1600
    assert [e["type"] for e in events] == [
        "CARD_DRAWN", "PLAYER_MOVED", "CASH_CHANGED", "CASH_CHANGED", "CASH_CHANGED", "RENT_PAID",
    ]
    assert events[-1]["payload"]["amount"] == 100


def test_chairman_debt_finances_only_remaining_recipients() -> None:
    engine = make_engine(seed=9, seats=4)
    payer = engine.state.players[0]
    payer.cash = 50
    engine.state.board[5].owner_id = payer.player_id
    engine._chance_deck = ["ELECTED_CHAIRMAN_PAY_EACH_PLAYER_50"]
    engine._rng.roll_dice = lambda: (3, 4)
    _, _, decision, _ = engine.advance_until_decision()
    assert decision["liquidation"]["owed_to_player_id"] == "p3"
    _, _, after, _ = engine.apply_action(action(decision, "mortgage_property", space_key="READING_RAILROAD"))
    assert [player.cash for player in engine.state.players] == [0, 1550, 1550, 1550]
    assert after["player_id"] == payer.player_id and after["decision_type"] == "POST_TURN_ACTION_DECISION"


def test_repairs_card_costs_houses_and_hotels() -> None:
    engine = make_engine(seed=5)
    player = engine.state.players[0]
    engine._chance_deck = ["GENERAL_REPAIRS"]

    engine.state.board[1].owner_id = player.player_id
    engine.state.board[1].houses = 2
    engine.state.board[3].owner_id = player.player_id
    engine.state.board[3].hotel = True

    cash_before = player.cash
    events: list[dict[str, Any]] = []
    engine._draw_card("CHANCE", player, events, turn_index=0, rolled_double=False)

    assert player.cash == cash_before - 150
    assert any(
        event["type"] == "CASH_CHANGED" and event["payload"]["reason"] == "GENERAL_REPAIRS"
        for event in events
    )
