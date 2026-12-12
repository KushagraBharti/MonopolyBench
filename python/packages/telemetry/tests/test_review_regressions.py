import json

import pytest

from monopoly_telemetry import build_summary, build_usage_report, init_run_files, write_usage_artifacts
from monopoly_telemetry.commit import repair_committed_tails, write_commit
from monopoly_telemetry.scorecard import _rank_players
from monopoly_telemetry.usage import _decision_usage_rows, _aggregate_usage, _cost_report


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


@pytest.mark.parametrize("costs", [[2.0, None], [None, 2.0], [0.0, 2.0]])
@pytest.mark.parametrize("same_decision", [False, True])
def test_unknown_cost_propagates_through_decision_player_model_and_run(costs, same_decision):
    attempts = [{"decision_id": "d" if same_decision else f"d{i}", "player_id": "p", "openrouter_model_id": "m",
                 "cost": cost, "accounting_status": "actual_openrouter_usage"} for i, cost in enumerate(costs)]
    decisions = _decision_usage_rows(attempts)
    report = _aggregate_usage("cost", attempts, decisions)
    expected = None if None in costs else sum(costs)
    assert report["totals"]["cost"] == expected
    assert report["by_player"]["p"]["cost"] == expected
    assert report["by_model"]["m"]["cost"] == expected
    assert report["known_cost_subtotal"] == sum(cost for cost in costs if cost is not None)
    cost_report = _cost_report(report)
    assert cost_report["total_actual_cost"] == expected
    assert cost_report["known_cost_subtotal"] == report["known_cost_subtotal"]
    assert cost_report["missing_cost_attempt_count"] == costs.count(None)
    if same_decision:
        assert decisions[0]["cost"] == expected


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


@pytest.mark.parametrize("second_cost", [0.3, None])
def test_summary_total_cost_is_unknown_when_any_call_cost_is_missing(tmp_path, second_cost):
    from monopoly_telemetry import build_summary
    files = init_run_files(tmp_path, "spend")
    usage = [{"cost": 0.2, "prompt_tokens": 5, "completion_tokens": 1},
             {"prompt_tokens": 5, "completion_tokens": 1} if second_cost is None else
             {"cost": second_cost, "prompt_tokens": 5, "completion_tokens": 1}]
    for i, row in enumerate(usage):
        files.write_decision({"phase": "decision_resolved", "decision_id": str(i),
                              "attempts": [{"raw_response": {"usage": row}}]})
    token_usage = build_summary(files)["token_usage"]
    assert token_usage is not None
    assert token_usage["known_cost_subtotal"] == 0.2 + (second_cost or 0)
    assert token_usage["total_cost"] == (None if second_cost is None else round(0.2 + second_cost, 6))


def test_hidden_files_are_not_cost_or_commit_evidence(tmp_path):
    from monopoly_telemetry.usage import build_usage_report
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


def test_model_and_player_groups_keep_known_spend_beside_unknown_cost():
    attempts = [
        {"run_id": "r", "decision_id": "d1", "attempt_index": 0, "player_id": "p1", "openrouter_model_id": "m",
         "cost": 1.25, "accounting_status": "actual_openrouter_usage"},
        {"run_id": "r", "decision_id": "d2", "attempt_index": 0, "player_id": "p1", "openrouter_model_id": "m",
         "cost": None, "accounting_status": "missing_openrouter_usage"},
    ]
    report = _aggregate_usage("r", attempts, _decision_usage_rows(attempts))
    for group in (report["by_model"]["m"], report["by_player"]["p1"]):
        assert group["cost"] is None and group["known_cost_subtotal"] == 1.25
    assert report["known_cost_subtotal"] == 1.25 and report["totals"]["cost"] is None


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
