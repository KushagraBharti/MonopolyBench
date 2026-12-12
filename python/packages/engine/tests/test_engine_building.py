import pytest

from monopoly_engine.board import SPACE_KEY_BY_INDEX

from .utils import action, begin_post_turn, make_engine


def _actions(decision):
    return {choice["action"] for choice in decision["legal_actions"]}


def _item(index, kind="HOUSE", count=1):
    return {"space_key": SPACE_KEY_BY_INDEX[index], "kind": kind, "count": count}


def test_build_requires_monopoly() -> None:
    engine = make_engine()
    engine.state.board[1].owner_id = "p1"
    engine.state.board[3].owner_id = "p2"
    assert "build_houses_or_hotel" not in _actions(begin_post_turn(engine))


def test_mortgage_build_and_sale_update_the_next_legal_menu() -> None:
    engine = make_engine()
    player = engine.state.players[0]
    space = engine.state.board[1]
    space.owner_id = engine.state.board[3].owner_id = player.player_id
    engine.state.bank.houses_remaining = 1
    decision = begin_post_turn(engine)
    cash = player.cash

    _, events, decision, _ = engine.apply_action(action(decision, "mortgage_property", space_key=SPACE_KEY_BY_INDEX[1]))
    assert space.mortgaged and player.cash == cash + 30
    assert any(event["type"] == "PROPERTY_MORTGAGED" for event in events)
    assert "build_houses_or_hotel" not in _actions(decision)

    move = action(decision, "unmortgage_property", space_key=SPACE_KEY_BY_INDEX[1])
    _, events, decision, _ = engine.apply_action(move)
    assert not space.mortgaged and player.cash == cash + 30 - 33
    assert any(event["type"] == "PROPERTY_UNMORTGAGED" for event in events)
    assert "build_houses_or_hotel" in _actions(decision)

    _, _, decision, _ = engine.apply_action(action(decision, "build_houses_or_hotel", build_plan=[_item(1)]))
    assert space.houses == 1 and player.cash == cash - 53
    assert engine.state.bank.houses_remaining == 0
    assert "mortgage_property" not in _actions(decision)
    assert "build_houses_or_hotel" not in _actions(decision)

    _, _, decision, _ = engine.apply_action(action(decision, "sell_houses_or_hotel", sell_plan=[_item(1)]))
    assert space.houses == 0 and player.cash == cash - 28
    assert engine.state.bank.houses_remaining == 1
    assert {"mortgage_property", "build_houses_or_hotel"} <= _actions(decision)


def test_even_building_enforced() -> None:
    engine = make_engine()
    engine.state.board[1].owner_id = engine.state.board[3].owner_id = "p1"
    decision = begin_post_turn(engine)
    # A balanced final group cannot excuse two consecutive purchases on one property.
    plan = [_item(1, count=2), _item(3, count=2)]
    with pytest.raises(ValueError, match="Uneven intermediate"):
        engine.apply_action(action(decision, "build_houses_or_hotel", build_plan=plan))


def test_build_hotel_returns_houses_to_bank() -> None:
    engine = make_engine()
    for index in (1, 3):
        engine.state.board[index].owner_id = "p1"
        engine.state.board[index].houses = 4
    bank = engine.state.bank
    houses, hotels = bank.houses_remaining, bank.hotels_remaining
    player = engine.state.players[0]
    cash = player.cash
    decision = begin_post_turn(engine)
    engine.apply_action(action(decision, "build_houses_or_hotel", build_plan=[_item(1, "HOTEL")]))
    assert engine.state.board[1].hotel and engine.state.board[1].houses == 0
    assert bank.hotels_remaining == hotels - 1 and bank.houses_remaining == houses + 4
    assert player.cash == cash - 50


def test_sell_hotel_requires_bank_houses() -> None:
    engine = make_engine()
    player = engine.state.players[0]
    engine.state.board[1].owner_id = engine.state.board[3].owner_id = player.player_id
    engine.state.board[1].hotel = True
    engine.state.board[3].houses = 4
    engine.state.bank.houses_remaining = 3
    assert "sell_houses_or_hotel" not in _actions(engine._build_post_turn_action_decision(player))

    # A different group may enable the sale action. The selected hotel must still
    # leave enough houses in the bank at the end of the atomic sale plan.
    for index in (6, 8, 9):
        engine.state.board[index].owner_id = player.player_id
        engine.state.board[index].houses = 1
    decision = begin_post_turn(engine)
    sale = action(decision, "sell_houses_or_hotel", sell_plan=[_item(1, "HOTEL")])
    before = engine.get_snapshot()
    with pytest.raises(ValueError, match="Insufficient bank houses"):
        engine.apply_action(sale)
    assert engine.get_snapshot() == before
    sale["args"]["sell_plan"].append(_item(6))
    _, events, _, _ = engine.apply_action(sale)
    assert engine.state.bank.houses_remaining == 0
    assert engine.state.board[1].houses == 4 and not engine.state.board[1].hotel
    assert [e["type"] for e in events if e["type"].endswith("_SOLD")] == ["HOTEL_SOLD", "HOUSE_SOLD"]


def test_rent_uses_houses_and_hotels() -> None:
    engine = make_engine()
    owner = engine.state.players[0]
    space = engine.state.board[1]
    space.owner_id = owner.player_id

    space.houses = 2
    assert engine._calculate_rent(space, owner, dice_total=0) == 30

    space.houses = 0
    space.hotel = True
    assert engine._calculate_rent(space, owner, dice_total=0) == 250


def test_mortgaged_property_yields_no_rent() -> None:
    engine = make_engine()
    engine.state.active_player_id = "p1"
    engine.state.players[0].position = 10
    engine.state.board[14].owner_id = "p2"
    engine.state.board[14].mortgaged = True
    engine._rng.roll_dice = lambda: (2, 2)

    cash_before = engine.state.players[0].cash
    _, events, decision, _ = engine.advance_until_decision(max_steps=1)
    assert decision is not None
    assert all(event["type"] != "RENT_PAID" for event in events)
    assert engine.state.players[0].cash == cash_before
