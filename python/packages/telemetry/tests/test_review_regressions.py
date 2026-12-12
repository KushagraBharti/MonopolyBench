import json

import pytest

from monopoly_telemetry import build_scorecard, build_summary, build_usage_report, init_run_files, write_usage_artifacts
from monopoly_telemetry.commit import repair_committed_tails, write_commit
from monopoly_telemetry.scorecard import _rank_players
from monopoly_telemetry.experiment import build_review_cost_aggregate
from monopoly_telemetry.writer_jsonl import read_jsonl_strict


def test_net_worth_ranks_tie_independently_of_winner_and_cash():
    rows = {
        "a": {"player_id": "a", "final_net_worth_estimate": 1500, "winner": True, "final_cash": 1000, "primary_score": 1500},
        "b": {"player_id": "b", "final_net_worth_estimate": 1500, "winner": False, "final_cash": 700, "primary_score": 1500},
        "c": {"player_id": "c", "final_net_worth_estimate": 1000, "winner": False, "final_cash": 1000, "primary_score": 1000},
    }
    _rank_players(rows, {})
    assert [rows[key]["final_rank"] for key in rows] == [1, 1, 3]


def test_conflicting_later_commit_leaves_all_journals_unchanged(tmp_path):
    files = init_run_files(tmp_path, "conflict")
    for index in (1, 2):
        write_commit(files, {"decision_id": f"d{index}"},
                     {"decision_id": f"d{index}", "phase": "decision_resolved"},
                     [{"seq": index, "type": "EXPECTED"}])
    files.write_event({"seq": 1, "type": "EXPECTED"})
    files.write_event({"seq": 2, "type": "CORRUPTED"})
    paths = [files.actions_path, files.decisions_path, files.events_path]
    before = {path: path.read_bytes() if path.exists() else None for path in paths}
    with pytest.raises(ValueError, match="Conflicting"):
        repair_committed_tails(files)
    assert {path: path.read_bytes() if path.exists() else None for path in paths} == before


def test_unterminated_parseable_record_cannot_absorb_recovered_rows(tmp_path):
    files = init_run_files(tmp_path, "unterminated")
    for index in (1, 2):
        write_commit(files, {"decision_id": f"d{index}"},
                     {"decision_id": f"d{index}", "phase": "decision_resolved"},
                     [{"seq": index, "type": "EXPECTED"}])
    first = b'{"seq":1,"type":"EXPECTED"}'
    files.events_path.write_bytes(first)
    with pytest.raises(ValueError, match="incomplete trailing record"):
        repair_committed_tails(files)
    assert files.events_path.read_bytes() == first
    assert not files.actions_path.exists() and not files.decisions_path.exists()


def test_damaged_decisions_cannot_publish_a_partial_bill(tmp_path):
    files = init_run_files(tmp_path, "malformed")
    files.write_decision({"phase": "decision_resolved", "decision_id": "d",
                          "attempts": [{"raw_response": {"usage": {"cost": 2.5}}}]})
    files.write_json_artifact(files.usage_path, {"prior": True})
    with files.decisions_path.open("ab") as handle:
        handle.write(b'{broken}\n')
    for read in (build_summary, build_usage_report, write_usage_artifacts):
        with pytest.raises(ValueError, match="decisions.jsonl:2"):
            read(files)
    assert json.loads(files.usage_path.read_bytes()) == {"prior": True}
    assert not files.usage_attempts_path.exists()


@pytest.mark.parametrize("journal", ["actions", "decisions"])
def test_missing_interior_commit_record_is_not_appended_out_of_order(tmp_path, journal):
    files = init_run_files(tmp_path, "interior")
    for index in (1, 2):
        action = {"decision_id": f"d{index}"}
        decision = {"decision_id": f"d{index}", "phase": "decision_resolved"}
        events = [{"seq": index, "type": "EXPECTED"}]
        write_commit(files, action, decision, events)
        files.write_action(action)
        files.write_decision(decision)
        files.write_event(events[0])
    path = getattr(files, f"{journal}_path")
    remaining = json.loads(path.read_text().splitlines()[1])
    path.write_text(json.dumps(remaining) + "\n")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="append tail"):
        repair_committed_tails(files)
    assert path.read_bytes() == before


def test_partial_bill_propagates_through_every_usage_artifact(tmp_path):
    files = init_run_files(tmp_path, "spend")

    def record(player, decision, costs):
        files.write_decision({
            "phase": "decision_resolved", "run_id": files.run_id, "turn_index": 1,
            "decision_id": decision, "decision_type": "JAIL_DECISION",
            "player_id": player, "openrouter_model_id": f"model/{player}",
            "attempts": [{"raw_response": {"usage": {"prompt_tokens": 5, "cost": cost}}} for cost in costs],
        })

    record("a", "d1", [0.0, 2.0])
    record("a", "d2", [0.5])
    assert build_summary(files)["token_usage"]["total_cost"] == 2.5
    record("b", "d3", [2.0, None])  # Missing retry charge.
    record("c", "d4", [None, 2.0])  # Only the retry charge is known.
    record("d", "d5", [None])
    record("d", "d6", [2.0])  # A later decision must not erase the missing bill.
    record("e", "d7", [2.0])
    record("e", "d8", [None])
    report = write_usage_artifacts(files)
    costs = json.loads(files.cost_report_path.read_bytes())
    summary = build_summary(files)["token_usage"]
    batch = build_review_cost_aggregate(batch_id="test", batch_type="full_game", entries=[
        {"run_id": files.run_id, "run_dir": str(files.run_dir), "status": "completed"},
    ])
    decisions = read_jsonl_strict(files.usage_decisions_path)
    assert [row["cost"] for row in decisions] == [2.0, 0.5, None, None, None, 2.0, 2.0, None]
    assert costs["total_actual_cost"] is summary["total_cost"] is report["totals"]["cost"] is None
    assert costs["known_cost_subtotal"] == summary["known_cost_subtotal"] == report["known_cost_subtotal"] == 10.5
    assert costs["missing_cost_attempt_count"] == report["missing_cost_attempt_count"] == 4
    for artifact in (report, costs, batch):
        for namespace, prefix in (("by_player", ""), ("by_model", "model/")):
            groups = artifact[namespace]
            assert groups[prefix + "a"]["cost"] == 2.5
            for player in ("b", "c", "d", "e"):
                assert groups[prefix + player]["cost"] is None
                assert groups[prefix + player]["known_cost_subtotal"] == 2.0
    for group in (batch["totals"], batch["by_run"]["spend"], batch["by_turn"][0],
                  batch["by_decision_type"]["JAIL_DECISION"]):
        assert group["cost"] is None and group["known_cost_subtotal"] == 10.5
        assert group["missing_cost_attempt_count"] == 4
    assert batch["review_cost_aggregate_version"] == "review_cost_aggregate_v2"


def test_batch_billing_uses_only_the_matching_run_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "usage_attempts.jsonl").write_text('{"cost":9000}\n')
    entries = [{"run_id": "missing", "status": "failed"}]
    for run_id, cost in (("first", 1.0), ("second", 2.0)):
        files = init_run_files(tmp_path, run_id)
        retried = run_id == "first"
        attempts = [{"raw_response": {"usage": {"cost": cost}}, "requested_model": "other" if retried else "seat"}]
        if retried:
            attempts.insert(0, {"raw_response": {"usage": {"cost": 0, "total_tokens": 30}}})
        files.write_decision({"phase": "decision_resolved", "run_id": run_id, "decision_id": "fixture",
                              "openrouter_model_id": "seat", "retry_used": retried,
                              "fallback_used": retried, "attempts": attempts})
        write_usage_artifacts(files)
        entries.append({"run_id": run_id, "run_dir": str(files.run_dir), "status": "completed"})
    batch = build_review_cost_aggregate(batch_id="test", batch_type="micro_suite", entries=entries)
    assert batch["call_count"] == 3 and batch["decision_count"] == 2
    totals = batch["totals"]
    assert totals["retry_call_count"] == totals["retry_decision_count"] == totals["fallback_call_count"] == 1
    assert totals["calls_on_retried_decisions"] == totals["calls_on_fallback_decisions"] == 2
    assert totals["fallback_decision_count"] == 1
    assert totals["total_tokens"] is None and totals["known_subtotals"]["total_tokens"] == 30
    assert totals["missing_by_field"]["total_tokens"] == 2
    assert batch["by_participant"]["seat"]["cost"] == 3 and batch["by_model"]["other"]["cost"] == 1
    queue = batch["manual_review_queue"]
    assert len(queue) == batch["eligible_review_items"] == 4 and not batch["omitted_review_items"]
    assert [item["run_id"] for item in queue if item["queue_item_type"] == "failed_run"] == ["missing"]
    for item in queue:
        if item["queue_item_type"] == "high_cost_call":
            assert item["decision_usage"]["run_id"] == item["run_id"]
            assert item["decision_usage"]["cost"] == item["cost"]
    assert batch["totals"]["cost"] is None and batch["totals"]["known_cost_subtotal"] == 3
    assert batch["missing_usage_ledger_count"] == 1
    ledger = files.usage_attempts_path
    ledger.write_bytes(ledger.read_bytes() * 2)
    with pytest.raises(ValueError, match="repeated resolved attempt"):
        build_review_cost_aggregate(batch_id="test", batch_type="micro_suite", entries=entries)


def test_reported_zero_has_priority_over_generation_and_aliases(tmp_path):
    files = init_run_files(tmp_path, "zero")
    usage = {
        "prompt_tokens": 0, "completion_tokens": 0, "cost": 0,
        "native_tokens": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "prompt_tokens_details": {"cached_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0},
        "completion_tokens_details": {"reasoning_tokens": 0, "reasoning": 3},
        "native_prompt_tokens": 4, "native_completion_tokens": 5, "native_total_tokens": 9,
        "cache_read_tokens": 6, "cache_write_tokens": 7, "cached_tokens": 8,
    }
    files.write_decision({"phase": "decision_resolved", "decision_id": "fixture", "attempts": [
        {"raw_response": {"usage": usage, "openrouter_generation": {"status": "ok", "data": {
            "total_cost": 2, "native_tokens_reasoning": 9, "native_tokens_cached": 10,
        }}}},
    ]})
    report = write_usage_artifacts(files)
    row, = read_jsonl_strict(files.usage_attempts_path)
    assert row["raw_usage"] == usage
    for field in ("cost", "native_prompt_tokens", "native_completion_tokens", "native_total_tokens",
                  "reasoning_tokens", "cached_tokens", "cache_read_tokens", "cache_write_tokens"):
        assert row[field] == report["totals"][field] == 0, field
    # A historical report can contain both provider fields and stale aliases.
    files.write_players({"players": [{"player_id": "p"}]})
    report["totals"].update({"input_tokens": 3, "output_tokens": 5})
    report["by_player"]["p"] = report["totals"]
    files.write_json_artifact(files.usage_path, report)
    scorecard = build_scorecard(files)
    for metrics in (scorecard["run"]["usage_metrics"], scorecard["players"][0]):
        assert metrics["total_input_tokens"] == metrics["total_output_tokens"] == metrics["total_tokens"] == 0


@pytest.mark.parametrize("journal", ["actions", "decisions"])
def test_unknown_record_rejects_repair_before_any_bytes_change(tmp_path, journal):
    files = init_run_files(tmp_path, "unknown")
    for index in (1, 2):
        write_commit(files, {"decision_id": f"d{index}"},
                     {"decision_id": f"d{index}", "phase": "decision_resolved"},
                     [{"seq": index, "type": "EXPECTED"}])
    files.write_action({"decision_id": "d1"})
    files.write_decision({"decision_id": "d1", "phase": "decision_resolved"})
    files.write_event({"seq": 1, "type": "EXPECTED"})
    if journal == "actions":
        files.write_action({"decision_id": "unknown"})
    else:
        files.write_decision({"decision_id": "unknown", "phase": "decision_resolved"})
    paths = [files.actions_path, files.decisions_path, files.events_path]
    before = {path: path.read_bytes() for path in paths}
    with pytest.raises(ValueError, match="Unknown"):
        repair_committed_tails(files)
    assert {path: path.read_bytes() for path in paths} == before


def test_hidden_files_are_not_cost_or_commit_evidence(tmp_path):
    files = init_run_files(tmp_path, "hidden-evidence")
    (files.run_dir / "calls").mkdir()
    (files.run_dir / "calls" / ".extra.json").write_text(json.dumps({
        "call_id": "injected", "decision_id": "d", "attempt_index": 0, "status": "received",
        "request": {"model": "test"}, "result": {"response_json": {"usage": {"cost": 123}}}}))
    (files.run_dir / "commits").mkdir()
    (files.run_dir / "commits" / ".write-partial.json").write_text("{not json")
    assert build_usage_report(files)["attempt_count"] == 0
    repair_committed_tails(files)  # The interrupted temporary is ignored, not parsed as a commit.
    assert not files.events_path.exists()


@pytest.mark.parametrize("usage,generation,expected", [
    ({"cost": 0, "is_byok": None}, {"is_byok": True}, None),  # Null flag: generation reveals BYOK, bill unknown.
    ({"cost": 0, "is_byok": True, "cost_details": {"upstream_inference_cost": None}},
     {"upstream_inference_cost": 1.25}, 1.25),  # Null upstream: generation supplies the bill.
    ({"cost": 0.5, "is_byok": False, "cost_details": {"upstream_inference_cost": None}},
     {"is_byok": True, "upstream_inference_cost": 0.4}, 0.5),  # An explicit false is kept.
    ({"cost": 0, "cost_details": {"upstream_inference_cost": 0}}, {"upstream_inference_cost": 2}, 0.0),  # Zero is real.
])
def test_null_billing_fields_fall_back_to_generation_metadata(usage, generation, expected):
    from monopoly_telemetry.usage import _normalize_usage
    raw = {"usage": usage, "openrouter_generation": {"status": "ok", "data": generation}}
    assert _normalize_usage(usage, raw)["cost"] == expected


def test_invalid_attempt_rate_divides_calls_by_calls_not_decisions():
    from monopoly_telemetry.scorecard import _apply_decision_metrics, _decision_row, _empty_player_score, _empty_run_metrics
    bad = {"validation_errors": ["No tool call found"]}
    entries = [
        {"decision_id": "d1", "player_id": "p1", "fallback_used": True, "retry_used": True, "attempts": [bad, bad]},
        {"decision_id": "d2", "player_id": "p1", "attempts": [{}]},
        {"decision_id": "d3", "player_id": "p2", "automated": True, "attempts": []},
    ]
    by_player = {pid: _empty_player_score({"player_id": pid}) for pid in ("p1", "p2")}
    run_metrics = _empty_run_metrics("rate-run", {}, [], [], [])
    _apply_decision_metrics(by_player, run_metrics, [_decision_row(entry) for entry in entries])
    reliability = run_metrics["reliability_metrics"]
    # Two invalid calls out of three calls, not two per two model decisions (the old 100%).
    assert reliability["invalid_attempt_rate"] == pytest.approx(2 / 3)
    assert reliability["invalid_decision_rate"] == pytest.approx(1 / 3)
    assert run_metrics["decision_stats"]["attempts"] == 3
    assert by_player["p1"]["invalid_attempt_rate"] == pytest.approx(2 / 3)
    assert by_player["p2"]["invalid_attempt_rate"] is None  # A baseline seat made no model calls.
    assert by_player["p2"]["valid_first_response_count"] == 0
    assert by_player["p2"]["valid_first_response_rate"] is None
    assert by_player["p1"]["valid_first_response_rate"] == 0.5
