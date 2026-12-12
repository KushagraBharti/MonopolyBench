"""One hand-balanced journal, including the cases that used to be double-counted."""
from __future__ import annotations

import csv
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import zipfile

import pytest

from monopoly_telemetry.board import load_board_spec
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

    trade = {"initiator_player_id": "A", "counterparty_player_id": "B", "max_exchanges": 20}
    deed = {"cash": 0, "properties": ["MEDITERRANEAN_AVENUE"], "get_out_of_jail_cards": 0}
    money = {"cash": 60, "properties": [], "get_out_of_jail_cards": 0}
    emit("LLM_DECISION_REQUESTED", decision_id="d", player_id="A")
    emit("LLM_PRIVATE_THOUGHT", "A", player_id="A", decision_id="d", thought="do not print")
    proposal = emit("TRADE_PROPOSED", "A", **trade, exchange_index=0, offer=deed, request=money)
    emit("TRADE_COUNTERED", "B", **trade, exchange_index=1, offer=money, request=deed)
    emit("TRADE_ACCEPTED", "A", **trade, exchange_index=1, offer=money, request=deed)
    cash("B", -60, "TRADE_CASH")
    cash("A", 60, "TRADE_CASH")
    emit("PROPERTY_TRANSFERRED", from_player_id="A", to_player_id="B", space_index=1, mortgaged=True)
    cash("B", -3, "MORTGAGE_INTEREST")
    pledge("B", 1, -33)

    emit("AUCTION_STARTED", property_space="BOARDWALK", initiator_player_id="A")
    emit("AUCTION_BID_PLACED", "B", bidder_player_id="B", bid_amount=300, property_space="BOARDWALK")
    emit("AUCTION_PLAYER_DROPPED", "A", player_id="A", property_space="BOARDWALK")
    purchase("B", 39, 300, "auction_bid")
    emit("AUCTION_ENDED", winning_bid=300, winner_player_id="B", reason="SOLD", property_space="BOARDWALK")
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
    action = {"action": "propose_trade", "args": {}, "decision_id": "d", "private_thought": "do not print"}
    write_jsonl(run / "actions.jsonl", [{"decision_id": "d", "actor_player_id": "A", "action": action}])
    header = {"run_id": "test-run", "turn_index": 1, "decision_id": "d", "player_id": "A",
              "decision_type": "POST_TURN_ACTION_DECISION", "openrouter_model_id": "participant"}
    start = dict(header, phase="decision_started")
    end = dict(header, phase="decision_resolved", applied=True, final_action=action, latency_ms=0,
               attempts=[{"outcome": "refused", "validation_errors": ["Provider refused"], "call_id": "c0"},
                         {"outcome": "valid", "call_id": "c1", "requested_model": "alternate",
                          "raw_response": {"model": "alternate-2026"}}],
               emitted_event_ids=[proposal])
    write_jsonl(run / "decisions.jsonl", [start, start, end])
    write_jsonl(run / "usage_attempts.jsonl", [
        dict(header, call_id="c0", attempt_index=0, cost=0.50, latency_ms=0, input_tokens=0, prompt_tokens=9,
             gateway_charge=0.10, upstream_inference_cost=0.40, raw_usage={"is_byok": True}),
        dict(header, call_id="c1", attempt_index=1, cost=1.25, latency_ms=10, input_tokens=12,
             gateway_charge=0, upstream_inference_cost=1.25, raw_usage={"is_byok": False},
             requested_model_id="alternate", fallback_model_used=True),
        dict(header, call_id="unused", attempt_index=1, cost=None, applied=False),
    ])
    (run / "state").mkdir()
    board = [dict(s, owner_id=None, houses=0, hotel=False, mortgaged=False) for s in load_board_spec()["spaces"]]
    state = {"run_id": "test-run", "phase": "AWAITING_DECISION", "turn_index": 0, "board": board,
             "bank": {"houses_remaining": 32, "hotels_remaining": 12},
             "players": [{"player_id": p, "cash": 1250 if p == "A" else 1500} for p in "ABC"]}
    (run / "state/turn_0000.json").write_text(json.dumps(state))
    turn = events[-1]["turn_index"]
    state.update(turn_index=turn, phase="START_TURN")
    (run / f"state/turn_{turn:04d}.json").write_text(json.dumps(state))
    board[1].update(owner_id="A", mortgaged=True)
    board[39].update(owner_id="A")
    state.update(phase="GAME_OVER", players=[{"player_id": p, "cash": 2640 if p == "A" else 0} for p in "ABC"])
    (run / f"state/turn_{turn:04d}_snapshot_0001.json").write_text(json.dumps(state))
    (run / "players.json").write_text(json.dumps({"players": [{"player_id": p} for p in "ABC"]}))
    (run / "summary.json").write_text(json.dumps({
        "run_id": "test-run", "winner_player_id": "A", "turn_count": turn, "reason": "BANKRUPTCY",
        "players": {p: {"cash": 2640 if p == "A" else 0, "bankrupt": p != "A"} for p in "ABC"},
    }))
    return run


def _csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _check_archive(saved: Path, out: Path) -> None:
    # The cloud finalizer loads this module by path, outside the Python package.
    path = Path(__file__).resolve().parents[4] / "scripts/standardize_saved_games.py"
    spec = importlib.util.spec_from_file_location("cloud_analysis", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    original = saved / "analysis/expanded_metrics/summary.json"
    before = original.read_bytes()
    (saved / "notes.txt").write_text("unrelated")
    with pytest.raises(FileExistsError):
        module.generate_analysis(saved)
    # Two resolver stages, three usage records and four cloud requests.
    details = [
        dict(call_id=k, decision_id="d", resolver_stage=n, transport_attempt=t,
             cost_status="known" if cost is not None else "unknown", total_cost=cost, estimated_cost=9)
        for k, n, t, cost in (("lost", 0, 0, None), ("c0", 0, 1, .5), ("unused", 1, 0, None), ("c1", 1, 1, 1.25))
    ]
    cloud = saved / "cloud/execution_cost.json"
    cloud.parent.mkdir()
    cloud.write_text(json.dumps(dict(version="execution_cost_v1", calls=len(details), call_details=details)))
    manifest = module.export_archive(saved, out, plots=False, copy_run=True)
    tables = out / "analysis/tables"
    assert (out / "cloud/execution_cost.json").read_bytes() == cloud.read_bytes()
    absent, = _csv(tables / "cloud_calls_outside_usage.csv")
    summary, = _csv(tables / "run_summary.csv")
    assert absent["call_id"] == "lost" and summary["cloud_call_records"] == "4"
    assert (summary["cloud_cost"], summary["cloud_known_cost_subtotal"], summary["cloud_unknown_cost_calls"]) == (
        "", "1.75", "2")
    assert (manifest["counts"]["decision_starts"], manifest["counts"]["decision_rows"]) == (2, 1)
    assert manifest["source_sha256"]["decisions.jsonl"] == sha256((saved / "run/decisions.jsonl").read_bytes()).hexdigest()
    d, = _csv(tables / "decisions.csv")
    assert (d["selected_action_type"], d["latency_ms"], d["source_line"]) == ("propose_trade", "0", "3")
    assert all("do not print" not in p.read_text() for p in tables.glob("*.csv"))
    queue = _csv(tables / "review_queue.csv")
    assert queue and all((tables / p).is_file() for p in json.loads(queue[0]["artifact_paths"]).values())
    counter, = [e for e in _csv(tables / "events.csv") if e["event_type"] == "TRADE_COUNTERED"]
    assert counter["player_id"] == "B"
    a, *_ = _csv(tables / "model_usage.csv")
    assert (a["cost"], a["known_cost_subtotal"], a["missing_cost_calls"]) == ("", "1.75", "1")
    assert (a["credit_plus_byok"], a["known_credit_plus_byok_subtotal"], a["missing_credit_plus_byok_calls"]) == (
        "", "0.5", "1")
    calls = _csv(tables / "per_call_usage.csv")
    assert [c["credit_plus_byok"] for c in calls] == ["0.5", "0.0", ""]
    assert [(c["resolver_outcome"], c["response_model_id"]) for c in calls] == [
        ("refused", ""), ("valid", "alternate-2026"), ("", "")]
    assert (a["fallback_model_calls"], a["fallback_model_cost"], a["retry_attempts"]) == ("1", "1.25", "1")
    assert (a["input_tokens"], a["known_input_tokens_subtotal"], a["unlinked_calls"]) == ("", "12", "1")
    states = [s for s in _csv(tables / "state_by_turn_player.csv") if s["player_id"] == "A"]
    assert [s["canonical"] for s in states] == ["True", "True", "False"]
    assert (states[-1]["phase"], states[-1]["net_worth_estimate"]) == ("GAME_OVER", "3070")
    with zipfile.ZipFile(out / f"{saved.name}-analysis.zip") as bundle:
        assert set(bundle.namelist()) == {p.relative_to(out).as_posix() for p in (out / "analysis").rglob("*") if p.is_file()}
        assert all(bundle.read(n) == (out / n).read_bytes() for n in bundle.namelist())
    with pytest.raises(FileExistsError):
        module.export_archive(saved, out, plots=False)
    assert original.read_bytes() == before and (saved / "notes.txt").read_text() == "unrelated"
    terminal = next((saved / "run/state").glob("*_snapshot_*.json"))
    original_state = terminal.read_bytes()
    state = json.loads(original_state)
    # The two brown deeds have the same list price and mortgage principal.
    state["board"][3].update(owner_id="A", mortgaged=True)
    state["board"][1].update(owner_id=None, mortgaged=False)
    terminal.write_text(json.dumps(state))
    bad = out.with_name("bad-ledger")
    with pytest.raises(ValueError, match="event ledger disagrees"):
        module.export_archive(saved, bad, plots=False)
    state = json.loads(original_state)
    state["bank"]["houses_remaining"] -= 1
    terminal.write_text(json.dumps(state))
    with pytest.raises(ValueError, match="building inventory"):
        module.export_archive(saved, bad, plots=False)
    terminal.write_bytes(original_state)
    marker = saved / "run/completion.json"
    marker.write_text('{"run_id":"test-run","finalized":true,"complete":true,"replay_status":"passed"}')
    with pytest.raises(ValueError, match="Completion marker"):
        module.export_archive(saved, bad, plots=False)
    marker.unlink()
    valid = cloud.read_bytes()
    cloud.write_bytes(valid.replace(b'"c0"', b'"elsewhere"'))
    with pytest.raises(ValueError, match="missing usage calls"):
        module.export_archive(saved, bad, plots=False)
    cloud.write_bytes(valid)
    calls = saved / "run/usage_attempts.jsonl"
    ledger = calls.read_bytes()
    calls.write_bytes(ledger.replace(b"alternate", b"other"))
    with pytest.raises(ValueError, match="conflicting requested_model_id"):
        module.export_archive(saved, bad, plots=False)
    rows = [json.loads(line) for line in ledger.splitlines()]
    rows[-1]["player_id"] = "B"  # only the interrupted call conflicts with the seat
    write_jsonl(calls, rows)
    with pytest.raises(ValueError, match="does not match"):
        module.export_archive(saved, bad, plots=False)
    calls.write_bytes(ledger.replace(b"unused", b"c1"))
    with pytest.raises(ValueError, match="repeated usage call"):
        module.export_archive(saved, bad, plots=False)
    assert not bad.exists()


def test_expanded_metrics_reconstructs_domain_episodes(tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    tmp_path = tmp_path / "game"
    run = _make_saved_game(tmp_path)
    result = analyze_saved_game(tmp_path)
    out = tmp_path / "analysis/expanded_metrics"
    assert (result["counts"]["decision_starts"], result["counts"]["resolved_decisions"]) == (2, 1)
    a, b, c = result["player_metrics"]
    assert a["invalid_attempts"] == 1
    assert a["trade_acceptance_rate_as_initiator"] == 1 and a["mean_trade_counteroffers"] == 1
    trade, = _csv(out / "trade_episodes.csv")
    assert (trade["offer_revisions"], trade["final_offer_player_id"]) == ("0", "B")
    roles = _csv(out / "trade_player_episodes.csv")
    assert [(r["trade_id"], r["role"], r["player_id"], r["other_player_id"]) for r in roles] == [
        (trade["trade_id"], "INITIATOR", "A", "B"), (trade["trade_id"], "COUNTERPARTY", "B", "A"),
    ]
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
    _check_archive(tmp_path, archive)
    bad = tmp_path / "rejected"
    (run / "summary.json").write_bytes((run / "summary.json").read_bytes().replace(b"2640", b"2639"))
    with pytest.raises(ValueError, match="cash ledger"):
        analyze_saved_game(tmp_path, bad)
    (run / "actions.jsonl").write_bytes((run / "actions.jsonl").read_bytes().replace(b"propose_trade", b"end_turn"))
    with pytest.raises(ValueError, match="action differs"):
        analyze_saved_game(tmp_path, bad)
    assert not bad.exists()
