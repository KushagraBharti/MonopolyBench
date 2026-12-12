import json
from pathlib import Path

import pytest

from monopoly_telemetry import (
    build_scorecard,
    init_run_files,
    write_scorecard_artifacts,
    write_trace_failure_artifacts,
    write_usage_artifacts,
)
from monopoly_telemetry.summary import build_summary
from monopoly_telemetry.writer_jsonl import read_jsonl_strict


def test_write_snapshot_does_not_overwrite_turn_file(tmp_path) -> None:
    run_files = init_run_files(tmp_path, "run-snapshots")

    start_turn = {"schema_version": "v1", "run_id": "run-snapshots", "turn_index": 1, "phase": "START_TURN"}
    decision = {"schema_version": "v1", "run_id": "run-snapshots", "turn_index": 1, "phase": "AWAITING_DECISION"}

    canonical_path = run_files.write_snapshot(start_turn)
    assert canonical_path.name == "turn_0001.json"
    assert json.loads(canonical_path.read_text(encoding="utf-8"))["phase"] == "START_TURN"

    variant_path = run_files.write_snapshot(decision)
    assert variant_path.name.startswith("turn_0001_decision_")
    assert variant_path.name.endswith(".json")
    assert json.loads(canonical_path.read_text(encoding="utf-8"))["phase"] == "START_TURN"
    assert json.loads(variant_path.read_text(encoding="utf-8"))["phase"] == "AWAITING_DECISION"
    # A resumed writer must skip prior suffixes, including a gap left by interrupted work.
    moved = variant_path.rename(run_files.snapshots_dir / "turn_0001_decision_0004.json")
    resumed = init_run_files(tmp_path, "run-snapshots")
    next_variant = resumed.write_snapshot({**decision, "active_player_id": "p2"})
    assert next_variant.name == "turn_0001_decision_0005.json"
    assert json.loads(moved.read_bytes()) == decision
    assert json.loads(canonical_path.read_bytes()) == start_turn


def test_run_files_exposes_research_artifact_paths_and_manifest(tmp_path) -> None:
    run_files = init_run_files(tmp_path, "run-artifacts")

    run_files.write_run_config({"schema_version": "v1", "run_id": "run-artifacts"})
    run_files.write_players({"schema_version": "v1", "players": []})
    run_files.write_seat_assignment({"schema_version": "v1", "assignments": []})
    run_files.write_summary({"schema_version": "v1", "run_id": "run-artifacts"})
    (run_files.run_dir / ".writer.lock").write_text("")
    (run_files.snapshots_dir / ".write-interrupted").write_text("partial")
    run_files.write_artifact_manifest()

    manifest = json.loads(run_files.artifact_manifest_path.read_text(encoding="utf-8"))
    by_label = {entry["label"]: entry for entry in manifest["artifacts"]}

    assert manifest["schema_version"] == "v1"
    assert manifest["run_id"] == "run-artifacts"
    assert not any(entry["relative_path"].split("/")[-1].startswith(".") for entry in manifest["artifacts"])
    assert by_label["run_config"]["exists"] is True
    assert by_label["players"]["exists"] is True
    assert by_label["seat_assignment"]["exists"] is True
    assert by_label["summary"]["exists"] is True
    assert by_label["scorecard"]["exists"] is False
    assert by_label["run_config"]["relative_path"] == "run_config.json"
    assert len(by_label["run_config"]["sha256"]) == 64


def _record_events(files, rows):
    for seq, (turn, kind, actor, payload) in enumerate(rows):
        files.write_event({
            "schema_version": "v1", "run_id": files.run_id, "event_id": f"evt-{seq}",
            "seq": seq, "turn_index": turn, "ts_ms": seq, "type": kind, "payload": payload,
            "actor": {"kind": "PLAYER" if actor else "ENGINE", "player_id": actor},
        })


def test_write_scorecard_artifacts_from_logs(tmp_path) -> None:
    files = init_run_files(tmp_path, "run-scorecard")
    offer = {"initiator_player_id": "p1", "counterparty_player_id": "p2"}
    _record_events(files, [
        (0, "PROPERTY_PURCHASED", "p1", {"player_id": "p1", "space_index": 1, "price": 60}),
        (0, "CASH_CHANGED", "p1", {"player_id": "p1", "delta": -60, "reason": "buy_property"}),
        (1, "RENT_PAID", "p2", {"from_player_id": "p2", "to_player_id": "p1", "amount": 12, "space_index": 1}),
        (2, "TRADE_PROPOSED", "p1", offer),
        (2, "TRADE_COUNTERED", "p2", offer),
        (2, "TRADE_REJECTED", "p1", offer),
        (2, "TRADE_PROPOSED", "p1", offer),
        (2, "TRADE_COUNTERED", "p2", offer),
        (2, "TRADE_COUNTERED", "p1", offer),
        (2, "TRADE_ACCEPTED", "p2", offer),
        (2, "PROPERTY_TRANSFERRED", None, {"from_player_id": "p1", "to_player_id": "p2", "space_index": 1}),
        (3, "PROPERTY_PURCHASED", "p2", {"player_id": "p2", "space_index": 3, "price": 30}),
        (3, "CASH_CHANGED", "p2", {"player_id": "p2", "delta": -30, "reason": "auction_bid"}),
        (3, "HOUSE_BUILT", "p2", {"player_id": "p2", "space_index": 3, "count": 1}),
        (3, "HOUSE_BUILT", "p2", {"player_id": "p2", "space_index": 1, "count": 2}),
    ])
    def record(actor, move, attempts):
        action = {"action": move}
        files.write_decision({
            "phase": "decision_resolved", "decision_id": move, "player_id": actor, "final_action": action,
            "attempts": attempts, "retry_used": len(attempts) > 1, "automated": not attempts,
            "fallback_used": bool(attempts and attempts[-1].get("validation_errors")),
        })
        files.write_action({"decision_id": move, "actor_player_id": actor, "action": action})

    bad = {"validation_errors": ["No tool call found"]}
    record("p1", "buy_property", [bad, {}])
    record("p1", "propose_trade", [{}])
    record("p2", "counter_trade", [])
    record("p1", "reject_trade", [bad, bad])
    files.write_summary({
        "winner_player_id": "p1", "turn_count": 4, "reason": "TURN_LIMIT",
        "players": {"p1": {"cash": 1580, "net_worth_estimate": 1580},
                    "p2": {"cash": 1310, "net_worth_estimate": 1580},
                    "p3": {"cash": 1500, "net_worth_estimate": 1500}},
    })
    card = write_scorecard_artifacts(files)
    a, b, idle = card["players"]
    assert json.loads(files.scorecard_path.read_bytes()) == card
    assert json.loads(files.scorecard_players_path.read_bytes()) == card["players"]
    assert read_jsonl_strict(files.scorecard_decisions_path) == card["decision_rows"]
    assert read_jsonl_strict(files.scorecard_events_path) == card["event_rows"]
    assert card["run"]["total_rent_paid"] == a["rent_collected"] == b["rent_paid"] == 12
    assert card["run"]["total_houses_built"] == b["houses_owned"] == 3
    assert card["run"]["strategic_descriptive_metrics"]["development_event_count"] == 2
    assert b["final_complete_color_group_count"] == b["final_developed_monopoly_count"] == 1
    # Five calls, three model decisions, one automated response.
    stats = card["run"]["decision_stats"]
    assert (stats["attempts"], stats["invalid_attempts"], a["retries_used"]) == (5, 3, 2)
    reliability = card["run"]["reliability_metrics"]
    assert reliability["invalid_attempt_rate"] == a["invalid_attempt_rate"] == 3 / 5
    assert reliability["invalid_decision_rate"] == 2 / 4
    assert a["valid_first_response_rate"] == 1 / 3
    assert b["invalid_attempt_rate"] is b["valid_first_response_rate"] is None
    assert b["valid_first_response_count"] == 0
    assert a["winner"] and a["primary_score"] == 1580
    assert (a["final_rank"], b["final_rank"], idle["final_rank"]) == (1, 1, 3)
    assert [row["rank"] for row in card["run"]["rankings"]] == [1, 1, 3]
    assert a["properties_bought_directly"] == b["properties_won_by_auction"] == 1
    assert a["properties_lost_by_trade"] == b["properties_acquired_by_trade"] == 1
    assert (a["counters_made"], b["counters_made"]) == (1, 2)
    assert (a["trades_rejected"], b["trades_rejected"]) == (1, 0)
    assert [row["player_id"] for row in card["event_rows"] if row["type"] == "TRADE_COUNTERED"] == ["p2", "p2", "p1"]
    assert card["scorecard_version"] == "scorecard_v4"


def test_bankruptcy_distinguishes_bank_repossession_from_creditor_transfers(tmp_path) -> None:
    files = init_run_files(tmp_path, "run-bankruptcy")
    _record_events(files, [
        (0, "PROPERTY_PURCHASED", "a", {"player_id": "a", "space_index": 1, "price": 60}),
        (0, "PROPERTY_PURCHASED", "a", {"player_id": "a", "space_index": 3, "price": 60}),
        (0, "HOUSE_BUILT", "a", {"player_id": "a", "space_index": 1, "count": 1}),
        (1, "CASH_CHANGED", "a", {"player_id": "a", "delta": 0, "reason": "BANKRUPTCY"}),
        (1, "CASH_CHANGED", "a", {"player_id": "a", "delta": 0, "reason": "BANKRUPTCY_ASSETS_TO_BANK"}),
        (2, "PROPERTY_PURCHASED", "b", {"player_id": "b", "space_index": 1, "price": 60}),
        (2, "PROPERTY_PURCHASED", "d", {"player_id": "d", "space_index": 6, "price": 100}),
        (3, "CASH_CHANGED", "b", {"player_id": "b", "delta": -42, "reason": "BANKRUPTCY_CASH"}),
        (3, "CASH_CHANGED", "c", {"player_id": "c", "delta": 42, "reason": "BANKRUPTCY_CASH"}),
        (3, "CASH_CHANGED", "b", {"player_id": "b", "delta": 0, "reason": "BANKRUPTCY"}),
        (3, "PROPERTY_PURCHASED", "c", {"player_id": "c", "space_index": 1, "price": 0}),
        # Several payers can fail on one birthday card. One has only a deed,
        # another has neither deeds nor cash to identify their creditor.
        (3, "CASH_CHANGED", "d", {"player_id": "d", "delta": 0, "reason": "BANKRUPTCY"}),
        (3, "PROPERTY_PURCHASED", "c", {"player_id": "c", "space_index": 6, "price": 0}),
        (3, "CASH_CHANGED", "e", {"player_id": "e", "delta": 0, "reason": "BANKRUPTCY"}),
        (3, "GAME_ENDED", None, {"winner_player_id": "c", "reason": "BANKRUPTCY"}),
    ])
    summary = build_summary(files)
    assert summary["winner_player_id"] == "c" and not summary["players"]["c"]["bankrupt"]
    assert summary["players"]["b"]["bankrupt"]
    assert summary["players"]["c"]["building_value_estimate"] == 0
    # A stale summary cannot mark the recorded winner bankrupt.
    summary["winner_player_id"] = None
    summary["players"]["c"]["bankrupt"] = True
    files.write_summary(summary)
    a, b, c, d, e = build_scorecard(files)["players"]
    assert a["bankruptcy_creditor_type"] == "bank" and a["properties_lost_by_bankruptcy"] == 2
    assert b["bankruptcy_creditor_player_id"] == "c" and b["properties_lost_by_bankruptcy"] == 1
    assert d["bankruptcy_creditor_player_id"] == "c" and e["bankruptcy_creditor_player_id"] is None
    assert c["opponents_bankrupted"] == 2 and not c["bankrupt"]
    assert c["winner"] and c["survival_censored"] and c["score_matrix"]["survival_score"] == 1.0
    assert c["final_property_count"] == 2 and c["final_building_value_estimate"] == 0
    files.write_snapshot({
        "turn_index": 3, "phase": "GAME_OVER", "players": [{"player_id": "e", "bankrupt_to": "c"}],
        "board": [{"index": 1, "owner_id": "c"}, {"index": 6, "owner_id": "c"}],
    })
    card = write_scorecard_artifacts(files)
    assert card["players"][2]["opponents_bankrupted"] == 3
    assert card["run"]["total_property_purchase_count"] == 4
    assert card["run"]["total_property_purchase_volume"] == 280


def test_scorecard_turn_observations_ignore_duplicate_snapshots_and_idle_seats(tmp_path) -> None:
    files = init_run_files(tmp_path, "turns")
    _record_events(files, [
        (0, "TURN_STARTED", None, {}),
        (0, "LLM_DECISION_REQUESTED", None, {"player_id": "a", "decision_type": "JAIL_DECISION"}),
        (0, "CASH_CHANGED", "a", {"player_id": "a", "delta": -1430, "reason": "RENT"}),
        (0, "LLM_DECISION_REQUESTED", None, {"player_id": "b", "decision_type": "TRADE_RESPONSE_DECISION"}),
        (0, "TURN_ENDED", None, {}),
        (1, "TURN_STARTED", None, {}),
        (1, "DICE_ROLLED", "b", {}),
        (1, "CASH_CHANGED", "b", {"player_id": "b", "delta": -1450, "reason": "RENT"}),
        (1, "CASH_CHANGED", "b", {"player_id": "b", "delta": 50, "reason": "MORTGAGE"}),
        (1, "TURN_ENDED", None, {}),
        (2, "TURN_STARTED", None, {}),
        (2, "DICE_ROLLED", "c", {}),
        (2, "CASH_CHANGED", "c", {"player_id": "c", "delta": -1500, "reason": "BANKRUPTCY_CASH"}),
        (2, "CASH_CHANGED", "c", {"player_id": "c", "delta": 0, "reason": "BANKRUPTCY"}),
        (2, "TURN_ENDED", None, {}),
    ])
    for _ in range(3):
        files.write_snapshot({"phase": "AWAITING_DECISION", "turn_index": 1,
                              "players": [{"player_id": "a", "cash": 70}, {"player_id": "b", "cash": 50}]})
    a, b, c = write_scorecard_artifacts(files)["players"]
    assert (a["jail_turns"], b["jail_turns"]) == (1, 0)
    assert (a["ended_turn_low_cash_count"], b["ended_turn_low_cash_count"], c["ended_turn_low_cash_count"]) == (1, 0, 0)
    assert b["lowest_cash_reached"] == 50


def test_terminal_holdings_compare_deeds_even_when_counts_match(tmp_path) -> None:
    files = init_run_files(tmp_path, "holdings")
    _record_events(files, [(0, "PROPERTY_PURCHASED", "a", {"player_id": "a", "space_index": 1, "price": 60})])
    files.write_snapshot({"turn_index": 0, "phase": "GAME_OVER", "board": [{"index": 3, "owner_id": "a"}]})
    with pytest.raises(ValueError, match="Derived holdings disagree"):
        write_scorecard_artifacts(files)
    assert not files.scorecard_path.exists()


def test_write_usage_artifacts_from_openrouter_actuals(tmp_path) -> None:
    run_files = init_run_files(tmp_path, "run-usage")
    run_files.write_decision(
        {
            "phase": "decision_resolved",
            "run_id": "run-usage",
            "turn_index": 0,
            "decision_id": "dec-usage",
            "decision_type": "BUY_OR_AUCTION_DECISION",
            "player_id": "p1",
            "openrouter_model_id": "model/a",
            "model_display_name": "a",
            "retry_used": True,
            "fallback_used": False,
            "fallback_reason": None,
            "attempts": [
                {
                    "raw_response": {
                        "id": "gen-1",
                        "choices": [{"finish_reason": "tool_calls"}],
                        "usage": {
                            "prompt_tokens": 10,
                            "completion_tokens": 5,
                            "total_tokens": 15,
                            "native_tokens": {
                                "prompt_tokens": 11,
                                "completion_tokens": 6,
                                "total_tokens": 17,
                            },
                            "completion_tokens_details": {"reasoning_tokens": 2},
                            "prompt_tokens_details": {"cached_tokens": 3},
                            "cost": 0.0123,
                        },
                    },
                    "openrouter_request_id": "req-1",
                    "openrouter_status_code": 200,
                    "latency_ms": 100,
                },
                {
                    # A saved lookup from another call was marked successful by an older client.
                    "raw_response": {"id": "gen-2", "choices": [{"finish_reason": "tool_calls"}],
                                     "openrouter_generation": {"status": "ok", "data": {
                                         "id": "gen-1", "total_cost": 4, "tokens_prompt": 500,
                                     }}},
                    "openrouter_request_id": "req-2",
                    "openrouter_status_code": 200,
                    "latency_ms": 200,
                },
            ],
        }
    )

    usage = write_usage_artifacts(run_files)
    attempts = read_jsonl_strict(run_files.usage_attempts_path)
    decisions = read_jsonl_strict(run_files.usage_decisions_path)
    cost_report = json.loads(run_files.cost_report_path.read_text(encoding="utf-8"))

    assert usage["source"] == "openrouter_actuals_only"
    assert usage["local_tokenizer_estimates_used"] is False
    assert usage["missing_usage_attempt_count"] == 1
    assert usage["totals"]["prompt_tokens"] == 10
    assert usage["totals"]["native_total_tokens"] == 17
    assert usage["totals"]["reasoning_tokens"] == 2
    assert usage["totals"]["cached_tokens"] == 3
    assert usage["totals"]["cost"] is None
    assert attempts[0]["accounting_status"] == "actual_openrouter_usage"
    assert attempts[0]["cost"] == 0.0123
    assert attempts[1]["accounting_status"] == "missing_openrouter_usage"
    assert decisions[0]["accounting_status"] == "partial_openrouter_usage"
    assert decisions[0]["cost"] is None
    assert usage["by_player"]["p1"]["cost"] is None
    assert cost_report["total_actual_cost"] is None
    assert cost_report["total_estimated_cost"] is None

    # An interrupted call can have generation usage and no matching action or decision.
    calls = run_files.run_dir / "calls"
    calls.mkdir()
    (calls / "extra.json").write_text(json.dumps({
        "call_id": "extra", "decision_id": "unapplied", "attempt_index": 0, "status": "received",
        "request": {"model": "model/a"}, "result": {"response_json": {"openrouter_generation": {
            "status": "ok", "data": {"total_cost": 0.1, "tokens_prompt": 3, "tokens_completion": 4},
        }}},
    }))
    summary = build_summary(run_files)
    assert summary["decision_stats"]["total_decisions"] == 1
    assert summary["token_usage"] == {
        "prompt_tokens": 13, "completion_tokens": 9, "total_tokens": 22,
        "total_cost": None, "known_cost_subtotal": 0.1123,
    }


def test_write_trace_failure_artifacts_from_logs(tmp_path) -> None:
    files = init_run_files(tmp_path, "run-analysis")
    trade = {"initiator_player_id": "p1", "counterparty_player_id": "p2"}
    auction = {"property_space": "READING_RAILROAD", "initiator_player_id": "p1"}
    rows = [
        ("RENT_PAID", None, {"from_player_id": "p2", "to_player_id": "p1", "amount": 500}),
        ("LLM_DECISION_REQUESTED", None, {"decision_id": "d1", "player_id": "p1"}),
        ("TRADE_PROPOSED", "p1", dict(trade, exchange_index=0)),
        ("LLM_DECISION_REQUESTED", None, {"decision_id": "d2", "player_id": "p2"}),
        ("TRADE_COUNTERED", "p2", dict(trade, exchange_index=1)),
        ("TRADE_EXPIRED", None, dict(trade, exchange_index=1)),
        ("AUCTION_STARTED", None, auction),
        ("AUCTION_BID_PLACED", "p1", dict(auction, bidder_player_id="p1", bid_amount=300)),
        ("AUCTION_ENDED", None, dict(auction, winner_player_id="p1", winning_bid=300)),
        ("AUCTION_STARTED", None, auction),
        ("AUCTION_BID_PLACED", "p1", dict(auction, bidder_player_id="p1", bid_amount=100)),
        ("AUCTION_ENDED", None, dict(auction, winner_player_id="p1", winning_bid=100)),
        ("PROPERTY_MORTGAGED", "p1", {"player_id": "p1", "amount": 200, "space_index": 39}),
        ("PROPERTY_PURCHASED", "p2", {"player_id": "p2", "price": 0, "space_index": 39}),
        ("TRADE_PROPOSED", "p1", dict(trade, exchange_index=0)),
    ]
    for seq, (kind, actor, payload) in enumerate(rows):
        files.write_event({"run_id": files.run_id, "turn_index": 3, "event_id": f"e{seq}", "seq": seq,
                           "type": kind, "actor": {"player_id": actor}, "payload": payload})
    files.write_decision({"phase": "decision_resolved", "run_id": files.run_id, "turn_index": 3,
                          "decision_id": "d1", "player_id": "p1", "emitted_event_ids": ["e2", "e3"],
                          "applied": True, "attempts": [
                              {"reason": "missing_tool_call", "validation_errors": ["No tool call", "Missing message"],
                               "openrouter_status_code": 200, "raw_response": {"choices": [{"error": {"code": 502}}]}},
                              {"outcome": "valid"}],
                          "final_action": {"action": "propose_trade", "public_message": "I believe you."}})
    files.write_decision({"phase": "decision_resolved", "run_id": files.run_id, "turn_index": 3,
                          "decision_id": "d2", "player_id": "p2", "emitted_event_ids": ["e4", "e5"],
                          "final_action": {"action": "counter_trade"}, "openrouter_model_id": "model/b",
                          "fallback_used": True, "fallback_reason": "malformed_after_retry", "retry_used": True,
                          "attempts": [{"validation_errors": ["Missing tool call"], "assistant_content": "A bluff."},
                                       {"validation_errors": ["Provider refused the response"]}]})

    files.replay_steps_path.touch()
    manual = {"origin": "manual", "queue_item_id": "human-1", "reason_for_review": "check counter"}
    prior = {"origin": "trace_analyzer_v2", "queue_item_id": "review-trace-v2-000002"}
    files.review_queue_path.write_text(json.dumps(manual) + "\n" + json.dumps(prior) + "\n")
    result = write_trace_failure_artifacts(files)
    findings = read_jsonl_strict(files.trace_findings_path) + read_jsonl_strict(files.failure_findings_path)
    assert len({f["finding_id"] for f in findings}) == len(findings)
    assert "repeated_auction_bidder" not in result["trace_summary"]["by_type"]
    assert result["trace_summary"]["by_type"]["large_rent_payment"] == 1
    assert result["failure_summary"]["by_type"] == {
        "provider_error": 1, "fallback_used": 1, "retry_failed": 1, "missing_tool_call": 1, "provider_refusal": 1,
    }
    error, = [f for f in findings if f["finding_type"] == "provider_error"]
    assert error["details"]["provider_error_code"] == 502 and len(error["details"]["validation_errors"]) == 2
    assert not error["supporting_action_ids"] and not error["supporting_event_ids"]
    taxonomy = json.loads((Path(__file__).resolve().parents[4] / "contracts/taxonomy/failure_taxonomy.json").read_bytes())
    assert taxonomy["failure_taxonomy_version"] == error["failure_taxonomy_version"]
    assert set(result["failure_summary"]["by_type"]) <= {label["label_id"] for label in taxonomy["labels"]}
    flag, = read_jsonl_strict(files.behavioral_flags_path)
    assert flag["details"]["text_sources"] == [
        {"channel": "assistant_content", "attempt_index": 0, "tool_index": None, "keyword": "bluff"}]
    queue = read_jsonl_strict(files.review_queue_path)
    assert sum(r["reason_for_review"] == "fallback_used" for r in queue) == 1
    assert queue[-1] == manual
    assert all(r["artifact_paths"]["replay"] == "replay_steps.jsonl" for r in queue[:-1])
    write_trace_failure_artifacts(files)
    assert queue == read_jsonl_strict(files.review_queue_path)
    a, b = read_jsonl_strict(files.negotiation_threads_path)
    assert a["thread_id"] == "e2" and a["events"][1]["player_id"] == "p2"
    assert [d["decision_id"] for d in a["decisions"]] == ["d1", "d2"]
    assert a["outcome"] == "TRADE_EXPIRED" and b["censored"] and b["unlinked_event_ids"] == ["e14"]
    assert len(read_jsonl_strict(files.auction_threads_path)) == 2
    assert [a["amount"] for a in read_jsonl_strict(files.asset_flow_path)] == [200, 0]
    timeline = json.loads(files.timeline_path.read_bytes())["items"]
    assert timeline[3]["decision_id"] == "d2" and timeline[3]["finding_ids"]
    assert all(len(e["finding_ids"]) == len(set(e["finding_ids"])) for e in timeline)
    with files.decisions_path.open("ab") as stream:
        stream.write(b"bad row\n")
    with pytest.raises(ValueError, match="decisions.jsonl:3: malformed"):
        write_trace_failure_artifacts(files)
    assert read_jsonl_strict(files.review_queue_path) == queue

    # A declared stop can censor one menu. Its start can exist even when
    # no action was applied. Preserve the event without inventing a grade.
    stopped = init_run_files(tmp_path, "interrupted")
    request = {"decision_id": "open", "player_id": "p1", "decision_type": "BUY_DECISION"}
    for i, (kind, data) in enumerate([("GAME_STARTED", {}), ("LLM_DECISION_REQUESTED", request),
                                      ("GAME_ENDED", {"reason": "STOPPED"})]):
        stopped.write_event({"run_id": stopped.run_id, "turn_index": 1, "event_id": f"e{i}", "seq": i,
                             "type": kind, "actor": {"player_id": None}, "payload": data})
    marker = {"schema_version": "v1", "run_id": stopped.run_id, "event_count": 2, "action_count": 0, "reason": "STOPPED"}
    path = stopped.run_dir / "operator_stop.json"
    stopped.write_json_artifact(path, marker)
    assert write_trace_failure_artifacts(stopped)["trace_summary"]["unanswered_request"] == "open"
    end, = read_jsonl_strict(stopped.review_queue_path)
    assert end["decision_id"] is None and all((stopped.run_dir / p).is_file() for p in end["artifact_paths"].values())
    stopped.write_decision(dict(request, run_id=stopped.run_id, turn_index=1, phase="decision_started"))
    assert write_trace_failure_artifacts(stopped)["failure_summary"]["total_findings"] == 0
    assert not json.loads(stopped.decision_index_path.read_bytes())["decisions"]
    stopped.write_json_artifact(path, dict(marker, action_count=1))
    with pytest.raises(ValueError, match="operator stop"):
        write_trace_failure_artifacts(stopped)
    path.unlink()
    with pytest.raises(ValueError, match="incomplete start"):
        write_trace_failure_artifacts(stopped)

