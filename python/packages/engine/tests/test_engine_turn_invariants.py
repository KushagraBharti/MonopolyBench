import pytest

from .utils import choose_action, make_engine


@pytest.mark.parametrize("extra_turns", [True, False])
def test_turn_rotation_after_doubles_and_ordinary_rolls(extra_turns: bool) -> None:
    engine = make_engine(seats=4, max_turns=6, allow_extra_turns=extra_turns)
    rolls = iter([(2, 2)] * 3 + [(1, 3)] * 3)
    engine._rng.roll_dice = lambda: next(rolls)
    started_players = []
    while not engine.is_game_over():
        current = engine.state.active_player_id
        _, events, decision, snapshot = engine.advance_until_decision()
        if any(event["type"] == "TURN_STARTED" for event in events):
            started_players.append(current)
        if decision is None:
            player = engine.state.players[0]
            assert extra_turns and len(started_players) == 3
            assert player.in_jail and player.position == engine._jail_index and player.doubles_count == 0
            assert any(e["type"] == "SENT_TO_JAIL" and e["payload"]["reason"] == "THREE_DOUBLES" for e in events)
            continue
        assert snapshot["active_player_id"] == decision["player_id"]
        assert snapshot["turn_index"] == decision["turn_index"]
        engine.apply_action(choose_action(decision))

    if extra_turns:
        assert started_players == ["p1", "p1", "p1", "p2", "p3", "p4"]
        assert engine.state.players[0].in_jail
    else:
        assert started_players == ["p1", "p2", "p3", "p4", "p1", "p2"]
        assert not any(player.in_jail for player in engine.state.players)
