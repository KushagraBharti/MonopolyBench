from __future__ import annotations

import pytest
from monopoly_engine import load_jsonl, replay_actions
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


def test_birthday_finances_other_player_and_resumes_turn_owner():
    game = make_engine(seed=7, seats=4)
    recipient, debtor = game.state.players[:2]
    debtor.cash = 5
    game.state.board[5].owner_id = debtor.player_id
    events = []
    decision, _ = game._apply_card_effect(
        "COMMUNITY_CHEST", "BIRTHDAY_COLLECT_10_FROM_EACH_PLAYER", recipient, events, turn_index=0, rolled_double=False)
    assert decision["player_id"] == debtor.player_id
    game._request_decision(decision, events)
    _, _, decision, _ = game.apply_action(action(decision, "mortgage_property", space_key=SPACE_KEY_BY_INDEX[5]))
    assert debtor.cash == 95 and not debtor.bankrupt
    assert recipient.cash == 1530
    assert decision["player_id"] == recipient.player_id
    assert game.state.turn_index == 0


def test_jail_exit_birthday_request_names_the_debtor():
    game = make_engine(seed=7, seats=4)
    drawer, debtor = game.state.players[:2]
    drawer.position, drawer.in_jail = 10, True
    debtor.cash = 5
    game._community_chest_deck = ["BIRTHDAY_COLLECT_10_FROM_EACH_PLAYER"]
    game._rng.roll_dice = lambda: (3, 4)
    _, _, jail_decision, _ = game.advance_until_decision()
    _, events, debt, _ = game.apply_action(action(jail_decision, "pay_jail_fine"))
    assert debt["player_id"] == debtor.player_id
    requested = [event for event in events if event["type"] == "LLM_DECISION_REQUESTED"]
    assert requested[-1]["payload"]["player_id"] == debt["player_id"]


def test_jail_doubles_landing_on_unaffordable_rent_returns_current_snapshot():
    game = make_engine(seed=7, seats=4)
    player, owner = game.state.players[:2]
    player.position, player.in_jail, player.cash = 10, True, 1
    game.state.board[14].owner_id = owner.player_id
    game._rng.roll_dice = lambda: (2, 2)
    _, _, jail, _ = game.advance_until_decision()
    _, _, debt, snapshot = game.apply_action(action(jail, "roll_for_doubles"))
    assert debt["decision_type"] == "LIQUIDATION_DECISION"
    assert snapshot == game.get_snapshot()
    assert snapshot["phase"] == "AWAITING_DECISION"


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
    assert game.get_snapshot() == snapshot
    _, events, _, _ = game.apply_action(action(decision, "end_turn"))
    assert events[0]["type"] == "LLM_DECISION_RESPONSE"


def test_jsonl_accepts_unicode_separators_inside_messages(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text('{"message":"a\u2028b\u0085c"}\n', encoding="utf-8")
    assert load_jsonl(path) == [{"message": "a\u2028b\u0085c"}]


def test_mixed_house_hotel_plan_cannot_borrow_future_bank_inventory():
    game = make_engine(seed=7, seats=4)
    player = game.state.players[0]
    for i in (1, 3):
        game.state.board[i].owner_id = player.player_id
    game.state.bank.houses_remaining = 1
    plan = [{"space_index": i, "kind": kind, "count": count}
            for kind, count in [("HOUSE", 4), ("HOTEL", 1)] for i in (1, 3)]
    with pytest.raises(ValueError, match="Bank houses"):
        game._validate_build_plan(player, plan)
    assert game.state.board[1].houses == 0


def test_terminal_replay_rejects_extra_actions():
    with pytest.raises(ValueError, match="Extra action"):
        replay_actions(seed=1, players=[{"player_id": "p0", "name": "P0"}], run_id="audit",
                       max_turns=0, actions=[{"decision_id": "impossible"}])


def test_last_birthday_debtor_bankruptcy_emits_no_unanswered_decision():
    game = make_engine(seed=7, seats=4)
    recipient, debtor = game.state.players[:2]
    for player in game.state.players[2:]:
        player.bankrupt = True
    debtor.cash = 0
    events = []
    decision, _ = game._apply_card_effect(
        "COMMUNITY_CHEST", "BIRTHDAY_COLLECT_10_FROM_EACH_PLAYER", recipient, events,
        turn_index=0, rolled_double=False,
    )
    game._request_decision(decision, events)
    _, terminal_events, next_decision, snapshot = game.apply_action(action(decision, "declare_bankruptcy"))
    assert snapshot["phase"] == "GAME_OVER"
    assert next_decision is None
    assert game.advance_until_decision()[2] is None
    assert not any(event["type"] == "LLM_DECISION_REQUESTED" for event in terminal_events)
    assert terminal_events[-1]["type"] == "GAME_ENDED"
