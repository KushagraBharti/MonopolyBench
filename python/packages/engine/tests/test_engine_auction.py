from monopoly_engine import Engine, replay_actions

from .utils import action, make_engine


def test_auction_rotation_settlement_and_replay() -> None:
    # Seed 5 lands on Baltic Avenue. Use the public step API for the entire turn
    # so replay must reconstruct the same rolls, auction order and cash changes.
    settings = dict(seed=5, run_id="sale", max_turns=None,
                    players=[{"player_id": f"p{i}", "name": f"P{i}"} for i in range(1, 4)])
    game = Engine(**settings)
    _, events, offer, _ = game.advance_until_decision()
    actions = []

    def apply(decision, name, **args):
        move = action(decision, name, **args)
        actions.append(move)
        _, emitted, next_decision, snapshot = game.apply_action(move)
        events.extend(emitted)
        assert snapshot == game.get_snapshot()
        return next_decision, [event["type"] for event in emitted]

    bidder, emitted = apply(offer, "start_auction")
    assert emitted == ["LLM_DECISION_RESPONSE", "AUCTION_STARTED", "LLM_DECISION_REQUESTED"]
    assert bidder["decision_type"] == "AUCTION_BID_DECISION"
    auction = bidder["state"]["auction"]
    assert auction["property_space_key"] == "BALTIC_AVENUE"
    assert auction["initiator_player_id"] == "p1"
    assert auction["active_bidders_player_ids"] == ["p2", "p3", "p1"]
    assert game.state.board[3].owner_id is None

    for invalid in (True, 10.5, "10", 0, 1501):
        assert game.validate_action_for_decision(action(bidder, "bid_auction", bid_amount=invalid))
    next_bidder, emitted = apply(bidder, "bid_auction", bid_amount=10)
    assert "AUCTION_BID_PLACED" in emitted
    assert next_bidder["player_id"] == "p3"
    auction = next_bidder["state"]["auction"]
    assert auction["current_leader_player_id"] == "p2" and auction["current_high_bid"] == 10
    assert game.validate_action_for_decision(action(next_bidder, "bid_auction", bid_amount=10))
    final_bidder, emitted = apply(next_bidder, "drop_out")
    assert "AUCTION_PLAYER_DROPPED" in emitted
    assert final_bidder["player_id"] == "p1"
    assert final_bidder["state"]["auction"]["active_bidders_player_ids"] == ["p2", "p1"]
    post, _ = apply(final_bidder, "drop_out")
    assert game.state.auction is None and game.state.board[3].owner_id == "p2"
    assert game.state.players[1].cash == 1490
    ended = next(event["payload"] for event in events if event["type"] == "AUCTION_ENDED")
    assert ended == {"property_space": "BALTIC_AVENUE", "winner_player_id": "p2",
                     "winning_bid": 10, "reason": "SOLD"}
    assert post["decision_type"] == "POST_TURN_ACTION_DECISION" and post["player_id"] == "p1"
    apply(post, "end_turn")
    _, emitted, pending, _ = game.advance_until_decision()
    assert pending and pending["player_id"] == "p2"
    events.extend(emitted)
    assert replay_actions(**settings, actions=iter(actions)) == events


def test_no_bidder_leaves_property_with_bank() -> None:
    game = make_engine()
    _, _, offer, _ = game.advance_until_decision()
    _, _, bidder, _ = game.apply_action(action(offer, "start_auction"))
    _, _, last, _ = game.apply_action(action(bidder, "drop_out"))
    assert last["decision_type"] == "AUCTION_BID_DECISION" and last["player_id"] == "p1"
    _, events, post, _ = game.apply_action(action(last, "drop_out"))
    assert game.state.auction is None and game.state.board[3].owner_id is None
    ended = next(event["payload"] for event in events if event["type"] == "AUCTION_ENDED")
    assert ended["reason"] == "NO_BIDS" and ended["winner_player_id"] is ended["winning_bid"] is None
    assert post["decision_type"] == "POST_TURN_ACTION_DECISION"


def test_bid_cap_settles_so_an_auction_cannot_stall_the_game() -> None:
    game = make_engine(max_auction_actions=1)
    _, _, offer, _ = game.advance_until_decision()
    _, _, bidder, _ = game.apply_action(action(offer, "start_auction"))
    _, events, post, _ = game.apply_action(action(bidder, "bid_auction", bid_amount=1))
    ended = next(event["payload"] for event in events if event["type"] == "AUCTION_ENDED")
    assert ended["reason"] == "MAX_ACTIONS"
    assert game.state.board[3].owner_id == "p2" and game.state.players[1].cash == 1499
    assert post["player_id"] == "p1"
