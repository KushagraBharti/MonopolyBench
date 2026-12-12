import pytest

from .utils import action, begin_post_turn, make_engine


def _bundle(cash=0, *properties):
    return {"cash": cash, "properties": list(properties), "get_out_of_jail_cards": 0}


def test_trade_happy_path_accept_transfers_cash_and_property() -> None:
    engine = make_engine()
    engine.state.board[1].owner_id = "p1"
    engine.state.board[1].mortgaged = True
    engine.state.board[3].owner_id = "p2"
    engine.state.players[0].cash = 500
    engine.state.players[1].cash = 300
    decision = begin_post_turn(engine)
    for invalid_cash in (None, True, 1.5, "100"):
        invalid = action(decision, "propose_trade", to_player_id="p2", offer=_bundle(invalid_cash), request=_bundle())
        assert engine.validate_action_for_decision(invalid)

    move = action(decision, "propose_trade", to_player_id="p2",
                  offer=_bundle(100, "MEDITERRANEAN_AVENUE"), request=_bundle(0, "BALTIC_AVENUE"))
    _, events, response, _ = engine.apply_action(move)
    assert response["decision_type"] == "TRADE_RESPONSE_DECISION"
    assert any(event["type"] == "TRADE_PROPOSED" for event in events)

    _, events, post, _ = engine.apply_action(action(response, "accept_trade"))
    assert engine.state.board[1].owner_id == "p2" and engine.state.board[3].owner_id == "p1"
    assert [p.cash for p in engine.state.players] == [400, 397]
    assert engine.state.board[1].mortgaged
    interest = [e["payload"] for e in events if e["payload"].get("reason") == "MORTGAGE_INTEREST"]
    assert [(item["player_id"], item["delta"]) for item in interest] == [("p2", -3)]
    assert any(event["type"] == "TRADE_ACCEPTED" for event in events)
    assert sum(event["type"] == "PROPERTY_TRANSFERRED" for event in events) == 2
    assert post["player_id"] == "p1" and engine.state.trade is None


def test_trade_counter_flips_actor_and_caps_at_max_exchanges() -> None:
    engine = make_engine(max_trade_exchanges=5)
    move = action(begin_post_turn(engine), "propose_trade", to_player_id="p2", offer=_bundle(30), request=_bundle())
    _, _, decision, _ = engine.apply_action(move)
    for step in range(5):
        author, responder = ("p1", "p2") if step % 2 == 0 else ("p2", "p1")
        assert decision["player_id"] == responder
        assert decision["state"]["trade"]["current_offer"]["from_player_id"] == author
        move = action(decision, "counter_trade", offer=_bundle(31 + step), request=_bundle())
        _, events, decision, _ = engine.apply_action(move)
        assert any(event["type"] == "TRADE_COUNTERED" and event["actor"]["player_id"] == responder for event in events)
    assert any(event["type"] == "TRADE_EXPIRED" for event in events)
    assert decision["decision_type"] == "POST_TURN_ACTION_DECISION"
    assert decision["player_id"] == "p1" and engine.state.trade is None


def test_trade_disallows_properties_with_buildings() -> None:
    engine = make_engine()
    engine.state.board[1].owner_id = engine.state.board[3].owner_id = "p1"
    engine.state.board[1].houses = 1
    decision = begin_post_turn(engine)
    for key, reason in (("MEDITERRANEAN_AVENUE", "with buildings"), ("BALTIC_AVENUE", "developed group")):
        move = action(decision, "propose_trade", to_player_id="p2", offer=_bundle(0, key), request=_bundle())
        with pytest.raises(ValueError, match=reason):
            engine.apply_action(move)


def test_trade_with_unaffordable_interest_can_be_rejected_but_not_accepted() -> None:
    engine = make_engine()
    engine.state.board[1].owner_id = "p1"
    engine.state.board[1].mortgaged = True
    engine.state.players[1].cash = 0
    move = action(begin_post_turn(engine), "propose_trade", to_player_id="p2",
                  offer=_bundle(0, "MEDITERRANEAN_AVENUE"), request=_bundle())
    _, _, response, _ = engine.apply_action(move)
    assert "accept_trade" not in {entry["action"] for entry in response["legal_actions"]}
    _, events, post, _ = engine.apply_action(action(response, "reject_trade"))
    assert any(event["type"] == "TRADE_REJECTED" for event in events)
    assert engine.state.board[1].owner_id == "p1"
    assert post["player_id"] == "p1" and engine.state.trade is None
