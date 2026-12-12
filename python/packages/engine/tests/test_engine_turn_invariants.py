import pytest

from .utils import choose_action, make_engine


@pytest.mark.parametrize("extra_turns", [True, False])
def test_turn_rotation_after_doubles_and_ordinary_rolls(extra_turns: bool) -> None:
    engine = make_engine(seats=4, max_turns=6, allow_extra_turns=extra_turns)
    rolls = iter([(2, 2), (1, 3), (1, 3), (1, 3), (1, 3), (1, 3)])
    engine._rng.roll_dice = lambda: next(rolls)
    started_players = []
    while not engine.is_game_over():
        _, events, decision, snapshot = engine.advance_until_decision()
        if any(event["type"] == "TURN_STARTED" for event in events):
            started_players.append(engine.state.active_player_id)
        assert snapshot["active_player_id"] == decision["player_id"]
        assert snapshot["turn_index"] == decision["turn_index"]
        engine.apply_action(choose_action(decision))

    expected = ["p1", "p2", "p3", "p4", "p1"]
    assert started_players == (["p1", *expected] if extra_turns else [*expected, "p2"])
