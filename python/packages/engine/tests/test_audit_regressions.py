from __future__ import annotations

import pytest
from monopoly_engine import replay_actions
from monopoly_engine.board import SPACE_KEY_BY_INDEX

from .utils import action, make_engine


def test_third_jail_roll_finances_fine_and_moves_once():
    game = make_engine(seed=7, seats=4)
    player = game.state.players[0]
    player.cash, player.position, player.in_jail, player.jail_turns = 0, 10, True, 2
    game.state.board[5].owner_id = player.player_id
    rolls = iter([(1, 2)])
    game._rng.roll_dice = lambda: next(rolls)
    _, _, decision, _ = game.advance_until_decision()
    _, _, debt, _ = game.apply_action(action(decision, "roll_for_doubles"))
    assert debt["decision_type"] == "LIQUIDATION_DECISION"
    assert not player.bankrupt
    _, events, next_decision, _ = game.apply_action(action(debt, "mortgage_property", space_key=SPACE_KEY_BY_INDEX[5]))
    assert player.cash == 50 and player.position == 13 and not player.in_jail
    assert not any(e["type"] == "DICE_ROLLED" for e in events)
    assert next_decision["decision_type"] == "BUY_OR_AUCTION_DECISION"


def test_bankrupt_jail_debtor_cannot_use_the_reserved_roll():
    game = make_engine(seats=3)
    player = game.state.players[0]
    player.cash, player.position, player.in_jail, player.jail_turns = 0, 10, True, 2
    game._rng.roll_dice = lambda: (1, 2)
    _, _, jail, _ = game.advance_until_decision()
    _, _, debt, _ = game.apply_action(action(jail, "roll_for_doubles"))
    _, events, decision, _ = game.apply_action(action(debt, "declare_bankruptcy"))
    assert player.bankrupt and player.position == 10
    assert decision is None and events[-1]["type"] == "TURN_ENDED"
    assert game.state.active_player_id == "p2"


def test_paid_jail_exit_collects_birthday_debt_then_resumes_drawer():
    game = make_engine(seed=7, seats=4)
    drawer, debtor = game.state.players[:2]
    drawer.position, drawer.in_jail = 10, True
    debtor.cash = 5
    game.state.board[5].owner_id = debtor.player_id
    game._community_chest_deck = ["BIRTHDAY_COLLECT_10_FROM_EACH_PLAYER"]
    game._rng.roll_dice = lambda: (3, 4)
    _, _, jail_decision, _ = game.advance_until_decision()
    assert jail_decision["decision_type"] == "JAIL_DECISION"
    _, events, debt, _ = game.apply_action(action(jail_decision, "pay_jail_fine"))
    assert not drawer.in_jail and drawer.position == 17 and drawer.cash == 1450
    assert any(e["type"] == "CASH_CHANGED" and e["payload"]["reason"] == "JAIL_FINE" for e in events)
    assert debt["player_id"] == debtor.player_id
    requested = [event for event in events if event["type"] == "LLM_DECISION_REQUESTED"]
    assert requested[-1]["payload"]["player_id"] == debt["player_id"]

    _, _, post, _ = game.apply_action(action(debt, "mortgage_property", space_key=SPACE_KEY_BY_INDEX[5]))
    assert not debtor.bankrupt and [p.cash for p in game.state.players] == [1480, 95, 1490, 1490]
    assert post["decision_type"] == "POST_TURN_ACTION_DECISION"
    assert post["player_id"] == drawer.player_id and game.state.turn_index == 0


def test_jail_doubles_finance_rent_without_an_extra_turn():
    game = make_engine()
    player, owner = game.state.players
    player.position, player.in_jail, player.jail_turns, player.cash = 10, True, 1, 5
    game.state.board[1].owner_id = player.player_id
    game.state.board[14].owner_id = owner.player_id
    game._rng.roll_dice = lambda: (2, 2)
    _, _, jail, _ = game.advance_until_decision()
    _, events, debt, snapshot = game.apply_action(action(jail, "roll_for_doubles"))
    assert not player.in_jail and player.jail_turns == 0 and player.position == 14
    assert any(event["type"] == "PLAYER_MOVED" for event in events)
    assert debt["decision_type"] == "LIQUIDATION_DECISION"
    assert snapshot == game.get_snapshot()
    assert snapshot["phase"] == "AWAITING_DECISION"
    assert "mortgage_property" in {entry["action"] for entry in debt["legal_actions"]}

    _, events, post, _ = game.apply_action(action(debt, "mortgage_property", space_key=SPACE_KEY_BY_INDEX[1]))
    assert game.state.board[1].mortgaged and player.cash == 23 and owner.cash == 1512
    assert [e["payload"]["amount"] for e in events if e["type"] == "RENT_PAID"] == [12]
    assert post["decision_type"] == "POST_TURN_ACTION_DECISION"
    game.apply_action(action(post, "end_turn"))
    assert game.state.active_player_id == owner.player_id


def test_invalid_build_or_sale_cannot_consume_the_pending_action():
    game = make_engine(seed=7, seats=4)
    player = game.state.players[0]
    for index in (1, 3):
        game.state.board[index].owner_id = player.player_id
        game.state.board[index].houses = 1
    game._rng.roll_dice = lambda: (1, 2)
    _, _, decision, snapshot = game.advance_until_decision()
    for kind in ("build", "sell"):
        for plan in ([], [{"space_key": SPACE_KEY_BY_INDEX[1], "kind": "HOUSE", "count": True}]):
            invalid = action(decision, f"{kind}_houses_or_hotel", **{f"{kind}_plan": plan})
            assert game.validate_action_for_decision(invalid)
            with pytest.raises(ValueError):
                game.apply_action(invalid)
    # A balanced final group cannot excuse consecutive purchases on one deed.
    uneven = [{"space_key": SPACE_KEY_BY_INDEX[i], "kind": "HOUSE", "count": 2} for i in (1, 3)]
    with pytest.raises(ValueError, match="Uneven intermediate"):
        game.apply_action(action(decision, "build_houses_or_hotel", build_plan=uneven))
    assert game.get_snapshot() == snapshot
    _, events, _, _ = game.apply_action(action(decision, "end_turn"))
    assert events[0]["type"] == "LLM_DECISION_RESPONSE"


def test_terminal_replay_rejects_extra_actions():
    with pytest.raises(ValueError, match="Extra action"):
        replay_actions(seed=1, players=[{"player_id": "p0", "name": "P0"}], run_id="audit",
                       max_turns=0, actions=[{"decision_id": "impossible"}])


def test_uncapped_birthday_bankruptcy_emits_no_unanswered_decision():
    game = make_engine(seats=4, max_turns=None)
    game.state.turn_index = 1_000_000
    recipient, eliminated, debtor, inactive = game.state.players
    eliminated.bankrupt = inactive.bankrupt = True
    eliminated.cash = inactive.cash = 0
    recipient.position = 10
    debtor.cash = 0
    game._community_chest_deck = ["BIRTHDAY_COLLECT_10_FROM_EACH_PLAYER"]
    game._rng.roll_dice = lambda: (3, 4)
    _, _, decision, _ = game.advance_until_decision()
    assert decision["player_id"] == debtor.player_id
    _, terminal_events, next_decision, snapshot = game.apply_action(action(decision, "declare_bankruptcy"))
    assert snapshot["phase"] == "GAME_OVER"
    assert next_decision is None
    assert game.advance_until_decision()[2] is None
    assert not any(event["type"] == "LLM_DECISION_REQUESTED" for event in terminal_events)
    assert terminal_events[-1]["type"] == "GAME_ENDED"
    assert terminal_events[-1]["payload"]["reason"] == "BANKRUPTCY"
