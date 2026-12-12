"""One hand-balanced journal, including the cases that used to be double-counted."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from monopoly_telemetry.expanded_metrics import analyze_saved_game
from monopoly_telemetry.writer_jsonl import write_jsonl


def _make_saved_game(saved: Path) -> Path:
    run = saved / "run"
    events = []

    def emit(kind, actor=None, **payload):
        seq = len(events)
        events.append({"run_id": "test-run", "event_id": f"e{seq}", "seq": seq, "turn_index": seq // 10,
                       "type": kind, "actor": {"kind": "PLAYER" if actor else "ENGINE", "player_id": actor},
                       "payload": payload})
        return f"e{seq}"

    def cash(player, delta, reason):
        emit("CASH_CHANGED", player, player_id=player, delta=delta, reason=reason)

    def pledge(player, index, amount):
        cash(player, amount, "MORTGAGE" if amount > 0 else "UNMORTGAGE")
        emit("PROPERTY_MORTGAGED" if amount > 0 else "PROPERTY_UNMORTGAGED",
             player, player_id=player, space_index=index, amount=abs(amount))

    def purchase(player, index, price, method="buy_property"):
        emit("PROPERTY_PURCHASED", player, player_id=player, space_index=index, price=price)
        if price:
            cash(player, -price, method)

    emit("GAME_STARTED")
    for delta in (-250, -240, 240, 250):
        cash("A", delta, "nested")
    cash("A", -40, "RENT")
    cash("B", 40, "RENT")
    emit("RENT_PAID", "A", from_player_id="A", to_player_id="B", amount=40)
    purchase("A", 1, 60)
    for amount in (30, -33, 30):
        pledge("A", 1, amount)

    trade = {"initiator_player_id": "A", "counterparty_player_id": "B"}
    deed, money = {"cash": 0, "properties": ["MEDITERRANEAN_AVENUE"]}, {"cash": 60, "properties": []}
    emit("LLM_DECISION_REQUESTED", decision_id="d", player_id="A")
    proposal = emit("TRADE_PROPOSED", "A", **trade, offer=deed, request=money)
    emit("TRADE_COUNTERED", "B", **trade, offer=money, request=deed)
    emit("TRADE_ACCEPTED", "A", **trade, offer=money, request=deed)
    cash("B", -60, "TRADE_CASH")
    cash("A", 60, "TRADE_CASH")
    emit("PROPERTY_TRANSFERRED", from_player_id="A", to_player_id="B", space_index=1, mortgaged=True)
    cash("B", -3, "MORTGAGE_INTEREST")
    pledge("B", 1, -33)

    emit("AUCTION_STARTED", property_space="BOARDWALK", initiator_player_id="A")
    emit("AUCTION_BID_PLACED", "B", bidder_player_id="B", bid_amount=300)
    emit("AUCTION_PLAYER_DROPPED", "A", player_id="A")
    purchase("B", 39, 300, "auction_bid")
    emit("AUCTION_ENDED", winning_bid=300, winner_player_id="B", reason="SOLD")
    pledge("B", 39, 200)
    cash("B", -1344, "BANKRUPTCY_CASH")
    cash("A", 1344, "BANKRUPTCY_CASH")
    cash("B", 0, "BANKRUPTCY")
    purchase("A", 39, 0)
    purchase("A", 1, 0)
    pledge("A", 39, -221)
    pledge("A", 1, 30)

    purchase("C", 3, 60)
    pledge("C", 3, 30)
    cash("C", -1470, "BANKRUPTCY_CASH")
    cash("C", 0, "BANKRUPTCY")
    cash("C", 0, "BANKRUPTCY_ASSETS_TO_BANK")
    emit("GAME_ENDED", winner_player_id="A", reason="BANKRUPTCY")
    write_jsonl(run / "events.jsonl", events)
    action = {"action": "propose_trade", "args": {}, "decision_id": "d"}
    write_jsonl(run / "actions.jsonl", [{"decision_id": "d", "actor_player_id": "A", "action": action}])
    header = {"run_id": "test-run", "turn_index": 1, "decision_id": "d", "player_id": "A",
              "decision_type": "POST_TURN_ACTION_DECISION"}
    start = dict(header, phase="decision_started")
    end = dict(header, phase="decision_resolved", applied=True, final_action=action, latency_ms=0,
               attempts=[{"outcome": "valid"}], emitted_event_ids=[proposal])
    write_jsonl(run / "decisions.jsonl", [start, start, end])
    (run / "state").mkdir()
    (run / "state/turn_0000.json").write_text(json.dumps({
        "turn_index": 0, "phase": "AWAITING_DECISION",
        "players": [{"player_id": p, "cash": 1250 if p == "A" else 1500} for p in "ABC"],
    }))
    (run / "players.json").write_text(json.dumps({"players": [{"player_id": p} for p in "ABC"]}))
    (run / "summary.json").write_text(json.dumps({
        "run_id": "test-run", "winner_player_id": "A",
        "players": {p: {"cash": 2640 if p == "A" else 0, "bankrupt": p != "A"} for p in "ABC"},
    }))
    return run


def _csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def test_expanded_metrics_reconstructs_domain_episodes(tmp_path: Path) -> None:
    run = _make_saved_game(tmp_path)
    result = analyze_saved_game(tmp_path)
    out = tmp_path / "analysis/expanded_metrics"
    assert (result["counts"]["decision_starts"], result["counts"]["resolved_decisions"]) == (2, 1)
    a, b, c = result["player_metrics"]
    assert a["trade_acceptance_rate_as_initiator"] == 1 and a["mean_trade_counteroffers"] == 1
    trade, = _csv(out / "trade_episodes.csv")
    assert (trade["offer_revisions"], trade["final_offer_player_id"]) == ("0", "B")
    assert (a["direct_property_purchase_count"], a["creditor_transfers_in"], a["auction_dropout_count"]) == (1, 2, 1)
    assert (b["auction_win_count"], b["auction_purchase_spend"], b["direct_property_purchase_count"]) == (1, 300, 0)
    assert (a["mortgage_cycle_count"], a["mortgage_financing_cost"], a["mortgage_all_payoff_cost"]) == (1, 3, 24)
    assert (b["mortgage_transferred_payoffs"], b["mortgage_open_at_end"], a["mortgage_open_at_end"]) == (1, 0, 1)
    assert (b["mortgage_transfer_interest"], b["mortgage_servicing_cost"]) == (3, 6)
    assert c["mortgage_returned_to_bank"] == 1 and c["mortgage_open_at_end"] == 0
    assert (a["initial_cash"], a["cash_max_drawdown"], a["rent_paid"]) == (1500, 490, 40)
    assert (a["cash_shocks_recovered"], a["mean_events_to_cash_recovery"], a["cash_shocks_censored"]) == (2, 2, 1)
    assert a["optimal_decision_status"] == "REQUIRES_DECLARED_ORACLE"
    with pytest.raises(FileExistsError):
        analyze_saved_game(tmp_path)
    bad = tmp_path / "rejected"
    (run / "summary.json").write_bytes((run / "summary.json").read_bytes().replace(b"2640", b"2639"))
    with pytest.raises(ValueError, match="cash ledger"):
        analyze_saved_game(tmp_path, bad)
    (run / "actions.jsonl").write_bytes((run / "actions.jsonl").read_bytes().replace(b"propose_trade", b"end_turn"))
    with pytest.raises(ValueError, match="action differs"):
        analyze_saved_game(tmp_path, bad)
    assert not bad.exists()
