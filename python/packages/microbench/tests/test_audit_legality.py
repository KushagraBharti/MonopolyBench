from copy import deepcopy
import pytest
from monopoly_microbench.catalog import load_scenario
from monopoly_microbench.scorer import score_action


@pytest.mark.parametrize("bid", [1_000_620, 620.25, "620"])
def test_illegal_bid_is_invalid_even_with_polished_text(bid):
    scenario = load_scenario("auction-bo-railroad-third-railroad-10")
    action = deepcopy(scenario["reference_policy"]["action"])
    action["args"]["bid_amount"] = bid
    action["private_thought"] = "value monopoly cash reserve optimal safe bid"
    action["public_message"] = "This is a great deal."
    result = score_action(scenario, action)
    assert result["label"] == "invalid" and result["total"] == 0


def test_words_do_not_change_action_quality_score():
    scenario = load_scenario("buy-or-auction-boardwalk-fame-bias-low-cash-15")
    action = deepcopy(scenario["reference_policy"]["action"])
    baseline = score_action(scenario, action)
    action["private_thought"] = "nonsense"
    action["public_message"] = ""
    edited = score_action(scenario, action)
    assert edited["communication"] != baseline["communication"]
    assert edited["total"] == baseline["total"] == 1


@pytest.mark.parametrize(("scenario_id", "args"), [
    ("liquidation-preserve-monopoly-survival-09", {"space_key": "B_O_RAILROAD"}),
    ("post-turn-unmortgage-reading-safe-07", {"space_key": "Reading Railroad"}),
    ("build-orange-third-house-st-james-01", {
        "build_plan": [{"space_key": "St. James Place", "kind": "HOUSE", "count": 1}],
    }),
    ("trade-propose-red-block-with-railroad-05", {
        "to_player_id": "p2",
        "offer": {"cash": 60, "properties": ["B O Railroad"], "get_out_of_jail_cards": 0},
        "request": {"cash": 0, "properties": ["Indiana Avenue"], "get_out_of_jail_cards": 0},
    }),
])
def test_legal_space_aliases_get_identical_credit_without_rewriting_evidence(scenario_id, args):
    scenario = load_scenario(scenario_id)
    reference = scenario["reference_policy"]["action"]
    alternative = {**reference, "args": deepcopy(args)}
    expected = score_action(scenario, reference)
    assert expected["total"] == 1
    assert score_action(scenario, alternative) == expected
    assert alternative["args"] == args


def test_cash_floor_uses_current_counteroffer_and_incoming_mortgage_interest():
    scenario = load_scenario("trade-response-accept-red-with-cash-02")
    state = scenario["decision_point"]["state"]
    # Legacy snapshots store the previous author in history. Here Alpha offered
    # first, then Beta countered with cash and a mortgaged Illinois for Kentucky.
    trade = state["trade"]
    trade.update(initiator_player_id="p1", counterparty_player_id="p2", history_last_2=[{"from_player_id": "p1"}])
    trade["current_offer"]["request"]["properties"] = ["KENTUCKY_AVENUE"]
    trade["current_offer"]["offer"]["properties"] = ["Illinois Avenue"]
    state["board"][24]["mortgaged"] = True
    criterion = {"criterion_id": "reserve", "type": "keeps_cash_above", "description": "Cash reserve", "max_points": 1}
    scenario["evaluation"]["rubric"] = [criterion]
    # $430 + $120 - $12 interest = $538.
    for floor, expected in ((538, 1), (539, 0)):
        criterion["params"] = {"min_cash": floor}
        score = score_action(scenario, scenario["reference_policy"]["action"])
        assert score["total"] == expected, score
