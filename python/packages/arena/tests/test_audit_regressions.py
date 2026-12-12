from __future__ import annotations

import asyncio
import json
import shutil

import pytest

from monopoly_arena import LlmRunner, OpenRouterResult, build_single_player_config
from monopoly_arena.long_campaign import _completed_run_exists, _jsonl_line_count, _resume_key
from monopoly_arena.prompting import build_trade_response_decision_focus
from monopoly_arena.replay_verification import build_replay_verification_report, write_replay_verification_artifacts
from monopoly_engine import Engine, load_jsonl
from monopoly_engine.board import SPACE_KEY_BY_INDEX
from monopoly_engine.models import TradeBundle, TradeExchange, TradeThread
from monopoly_telemetry import build_run_files, init_run_files
from monopoly_telemetry.commit import prepare_recovery, repair_committed_tails
from monopoly_telemetry.writer_jsonl import write_jsonl


def test_replay_and_campaign_read_whole_jsonl_records(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text('{"message":"a\u2028b\u0085c"}\n\n{"seq":2}\n', encoding="utf-8")
    assert load_jsonl(path) == [{"message": "a\u2028b\u0085c"}, {"seq": 2}]
    assert _jsonl_line_count(path) == 2
    path.write_text('[]\n')
    with pytest.raises(ValueError, match="expected an object"):
        load_jsonl(path)


def test_leaderboard_weights_independent_seeds_even_with_missing_rotations():
    from monopoly_arena.long_campaign import _leaderboard_payload
    def game(seed, rank, status="completed"):
        return {"seed": seed, "status": status, "players": [{"actor_id": "a", "final_rank": rank}]}
    def rank_estimate(entries):
        row = _leaderboard_payload({"campaign_id": "seed-blocks"}, entries)["rows"][0]
        assert row["final_rank"]["ci95"] is None
        return row["seed_block_inference"]["final_rank"]

    rotations = [game(1, rank) for rank in (1, 1, 2, 2)]
    single = rank_estimate(rotations)
    assert single["block_count"] == 1 and single["ci95"]["lower"] is single["ci95"]["upper"] is None
    entries = rotations + [game(2, 4, "resumed_completed"), game(3, 1, "failed")]
    two = rank_estimate(entries)
    assert two["block_count"] == 2 and two["limited_blocks"]
    assert two["mean"] == (1.5 + 4) / 2
    assert two["ci95"]["lower"] == 1.5 and two["ci95"]["upper"] == 4
    assert two == rank_estimate(entries[::-1])


def _players():
    return [build_single_player_config(player_id=f"p{i}", name=f"P{i}", openrouter_model_id="test/model")
            for i in range(4)]


@pytest.fixture(scope="module")
def example_game(tmp_path_factory):
    files = init_run_files(tmp_path_factory.mktemp("example"), "full-smoke")
    players = _players()
    runner = LlmRunner(seed=123, run_id=files.run_id, players=players, openrouter=object(),
                       run_files=files, max_turns=1, event_delay_s=0,
                       baseline_strategies={p.player_id: "always_buy" for p in players})
    asyncio.run(runner.run())
    assert _completed_run_exists(files.run_dir)
    return files


@pytest.fixture
def completed_run(tmp_path, example_game):
    # Damage an isolated copy. Never share mutable journals between cases.
    files = build_run_files(tmp_path / "runs", example_game.run_id)
    shutil.copytree(example_game.run_dir, files.run_dir, copy_function=shutil.copyfile)
    return files


@pytest.fixture
def replay_logs(tmp_path, example_game):
    # Replay diagnostics need the original inputs, not copies of every derived report.
    files = init_run_files(tmp_path / "runs", example_game.run_id)
    for path in (example_game.run_config_path, example_game.events_path, example_game.actions_path,
                 example_game.decisions_path):
        shutil.copyfile(path, files.run_dir / path.name)
    return files


@pytest.mark.parametrize("field,value", [("type", []), ("payload", None), ("decision_id", []),
                                         ("actor_player_id", "wrong-seat")])
def test_malformed_replay_fields_publish_a_failed_report(replay_logs, field, value):
    files = replay_logs
    path = files.actions_path if field in {"decision_id", "actor_player_id"} else files.events_path
    rows = load_jsonl(path)
    row = rows[0] if path == files.actions_path else next(r for r in rows if r["type"] == "LLM_DECISION_REQUESTED")
    row[field] = value
    write_jsonl(path, rows)
    before = path.read_bytes()
    report = write_replay_verification_artifacts(files)
    assert json.loads(files.replay_report_path.read_text()) == report
    assert report["status"] == report["state_status"] == report["artifact_status"] == "failed"
    assert path.name in report["error"]
    assert path.read_bytes() == before
    assert [step["event"] for step in load_jsonl(files.replay_steps_path)] == load_jsonl(files.events_path)


@pytest.mark.parametrize("journal,number", [("actions", b"NaN"), ("decisions", b"1e9999")])
def test_nonfinite_metadata_cannot_pass_replay_even_with_matching_inventory(completed_run, journal, number):
    files = completed_run
    path = files.run_dir / f"{journal}.jsonl"
    # Observational fields do not affect the engine, but still have to be valid evidence.
    path.write_bytes(path.read_bytes().replace(b"{", b'{"latency_ms":' + number + b',', 1))
    files.write_artifact_manifest()
    report = build_replay_verification_report(files)
    assert report["status"] == "failed" and path.name in report["error"]
    assert not _completed_run_exists(files.run_dir)


def _terminal_snapshot(files):
    path, = (p for p in files.snapshots_dir.glob("*.json") if json.loads(p.read_bytes())["phase"] == "GAME_OVER")
    return path


@pytest.mark.parametrize("evidence", ["bill", "snapshot"])
def test_matching_fingerprint_cannot_bless_nonfinite_completion_evidence(completed_run, evidence):
    files = completed_run
    path = files.cost_report_path if evidence == "bill" else _terminal_snapshot(files)
    data = json.loads(path.read_bytes())
    if evidence == "bill":
        data["total_actual_cost"] = float("nan")
    else:
        data["players"][0]["cash"] = float("inf")
    path.write_text(json.dumps(data))
    files.write_artifact_manifest()
    assert not _completed_run_exists(files.run_dir)


@pytest.mark.parametrize("tail", [
    pytest.param(b'{"broken":\n', id="json"),
    pytest.param(b'{"message":"\xce', id="utf8"),
    pytest.param(b'{"latency_ms":1e9999}\n', id="numeric-overflow"),
])
def test_replay_rejects_damaged_log_without_losing_diagnostic_steps(replay_logs, tail):
    files = replay_logs
    events = load_jsonl(files.events_path)
    with files.events_path.open("ab") as handle:
        handle.write(tail)
    report = write_replay_verification_artifacts(files)
    assert report["status"] == "failed" and "events.jsonl" in report["error"]
    steps = load_jsonl(files.replay_steps_path)
    assert [step["event"] for step in steps] == events
    for event, step in zip(events, steps):
        assert step["event_type"] == step["type"] == event["type"]
        assert step["event_seq"] == step["seq"] == event["seq"]
        assert step["actor"] == event["actor"] and step["payload"] == event["payload"]


def test_replay_identifies_duplicate_and_missing_actions(replay_logs):
    files = replay_logs
    first, _ = load_jsonl(files.actions_path)
    # A retried append duplicated a purchase in place of the next move.
    write_jsonl(files.actions_path, [first, first])
    report = build_replay_verification_report(files)
    assert report["status"] == "failed" and report["missing_actions"] == report["extra_actions"] == 1


@pytest.mark.parametrize("damage", ["only_starts", "missing_start", "reorder", "changed_move"])
def test_reconstruction_alone_cannot_replace_matching_resolutions(completed_run, damage):
    files = completed_run
    rows = load_jsonl(files.decisions_path)
    if damage == "only_starts":
        rows = [row for row in rows if row["phase"] == "decision_started"]
    elif damage == "missing_start":
        rows.pop(0)
    elif damage == "reorder":
        # The payloads still match by position. Only resolution identity is wrong.
        one, two = (row for row in rows if row["phase"] == "decision_resolved")
        one["decision_id"], two["decision_id"] = two["decision_id"], one["decision_id"]
    else:
        rows[-1]["final_action"]["public_message"] = "modified"
    write_jsonl(files.decisions_path, rows)
    # Even a fresh inventory and a perfectly replayable actions log cannot bless these rows.
    files.write_artifact_manifest()
    assert build_replay_verification_report(files)["status"] == "failed"
    assert not _completed_run_exists(files.run_dir)
    (files.run_dir / "completion.json").unlink()
    with pytest.raises(ValueError):
        prepare_recovery(files)


@pytest.mark.parametrize("damage", ["false_marker", "missing_digest", "missing_entry"])
def test_completed_game_requires_final_marker_and_hashed_inventory(completed_run, damage):
    files = completed_run
    if damage == "false_marker":
        marker = files.run_dir / "completion.json"
        marker.write_text(json.dumps({**json.loads(marker.read_text()), "complete": False}))
    else:
        manifest = json.loads(files.artifact_manifest_path.read_text())
        snapshot = next(item for item in manifest["artifacts"] if item["relative_path"].startswith("state/"))
        if damage == "missing_digest":
            del snapshot["sha256"]
        else:
            manifest["artifacts"].remove(snapshot)
        files.artifact_manifest_path.write_text(json.dumps(manifest))
    assert not _completed_run_exists(files.run_dir)


class ScriptedClient:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = 0

    async def create_chat_completion(self, **kwargs):
        assert self.replies, "Unexpected extra provider call"
        self.calls += 1
        reply = self.replies.pop(0)
        if isinstance(reply, OpenRouterResult):
            return reply
        return OpenRouterResult(True, 200, {
            "id": f"generation-{self.calls}", "usage": {"cost": 0.001},
            "choices": [{"message": {"tool_calls": [{"type": "function", "function": {
                "name": reply, "arguments": '{"public_message":"","private_thought":"test"}'}}]}}],
        }, None, None, f"request-{self.calls}")


def test_human_reviews_do_not_invalidate_completed_campaign_cell(completed_run):
    from monopoly_telemetry.review import append_review_label
    from monopoly_telemetry.writer_jsonl import append_jsonl
    from monopoly_arena.long_campaign import _run_campaign_row
    files = completed_run
    original = {path: path.read_bytes() for path in (files.events_path, files.actions_path, files.decisions_path)}
    append_review_label(files, {"notes": "Reviewed the action", "selected_labels": ["legal"]})
    append_jsonl(files.review_queue_path, {"queue_item_id": "manual", "decision_id": "d"})
    (files.snapshots_dir / ".write-interrupted").write_text("partial")
    (files.run_dir / ".writer.lock").write_text("")
    manifest = json.loads(files.artifact_manifest_path.read_text())
    for entry in manifest["artifacts"]:
        entry["relative_path"] = entry["relative_path"].replace("/", "\\")
    files.artifact_manifest_path.write_text(json.dumps(manifest))
    assert _completed_run_exists(files.run_dir)
    def no_client():
        raise AssertionError("A completed reviewed cell must not run again")
    result = asyncio.run(_run_campaign_row({"run_id": files.run_id, "runnable_with_long_runner": True},
        runs_root=files.run_dir.parent, openrouter_factory=no_client, resume=True))
    assert result["status"] == "resumed_completed"
    assert {path: path.read_bytes() for path in original} == original
    # Correct lengths alone do not establish that immutable evidence is untouched.
    pricing = files.run_dir / "launch_pricing_snapshot.json"
    pricing.write_bytes(pricing.read_bytes().replace(b"unavailable", b"manipulated"))
    assert not _completed_run_exists(files.run_dir)


def test_campaign_identity_ignores_execution_controls_but_tracks_model_treatment():
    from copy import deepcopy
    from monopoly_arena.long_campaign import _run_id
    config = {"benchmark_id": "b", "campaign_id": "c", "max_turns": 5, "max_trade_exchanges": 20,
              "max_auction_actions": 200, "cost_budget": 1, "execution_preflight_path": "old.json"}
    actors = [{"seat_index": 0, "actor_id": "a", "roster_slot_index": 0, "actor_type": "llm",
               "roster_actor_ref": "a#0", "openrouter_model_id": "model/one", "provider": {"only": ["p"]}}]
    def identity(cfg, cells):
        return (_run_id(campaign_id="c", seed=7, repetition_index=0, permutation_id="fixed", max_turns=5,
                        actors=cells, run_index=0, treatment_config=cfg), _resume_key(cfg, 7, 0, "fixed", cells))
    original = identity(config, actors)
    operational = {**config, "cost_budget": 50, "execution_preflight_path": "new.json", "dry_run": False,
                   "concurrency": 2, "maximum_preflight_age_hours": 5, "execution_order_seed": 99}
    assert identity(operational, actors) == original
    assert all(a != b for a, b in zip(identity({**config, "max_trade_exchanges": 21}, actors), original))
    for key, value in [("provider", {"only": ["new"]}), ("reasoning", {"effort": "high"}),
                       ("openrouter_model_id", "model/two"), ("display_name", "New Name")]:
        changed = deepcopy(actors)
        changed[0][key] = value
        assert all(a != b for a, b in zip(identity(config, changed), original))


@pytest.mark.parametrize("limit", [0, 1, 2])
def test_cli_stop_replays_only_the_recorded_action_boundary(tmp_path, monkeypatch, limit):
    from monopoly_arena import run

    client = ScriptedClient("buy_property", "end_turn")
    monkeypatch.setattr(run, "OpenRouterClient", lambda: client)
    args = ["--seed", "123", "--runs-dir", str(tmp_path / "runs"), "--run-id", "stopped", "--stop-after-decisions"]
    assert run.main([*args, str(limit)]) == 0
    files = build_run_files(tmp_path / "runs", "stopped")
    events = load_jsonl(files.events_path)
    actions = load_jsonl(files.actions_path)
    assert client.calls == len(actions) == limit
    if limit:
        assert actions[0]["action"]["action"] == "buy_property"
        final = json.loads(_terminal_snapshot(files).read_bytes())
        assert final["board"][9]["owner_id"] == actions[0]["actor_player_id"]
    assert events[-1]["payload"]["reason"] == "STOP_AFTER_DECISIONS"
    completion = json.loads((files.run_dir / "completion.json").read_text())
    assert completion["finalized"] is True and completion["complete"] is False
    assert not _completed_run_exists(files.run_dir)
    assert build_replay_verification_report(files)["status"] == "passed"
    manifest = json.loads(files.artifact_manifest_path.read_text())
    assert any(row.get("relative_path") == "operator_stop.json" and row.get("sha256")
               for row in manifest["artifacts"])
    stop_path = files.run_dir / "operator_stop.json"
    stop = json.loads(stop_path.read_text())
    assert stop["event_count"] == (len(events) - 1 if limit else 0)
    assert stop["action_count"] == limit
    if limit != 1:
        return
    # The purchase opens another menu. Only the recorded boundary permits skipping it.
    with pytest.raises(ValueError, match="operator-stopped"):
        _resume_run(files)
    for field, wrong in [("extra", "unexpected"), ("run_id", "other"), ("action_count", limit + 1),
                         ("event_count", len(events)), ("action_count", bool(limit)),
                         ("reason", "TURN_LIMIT"), ("reason", "OTHER")]:
        stop_path.write_text(json.dumps({**stop, field: wrong}))
        assert build_replay_verification_report(files)["status"] == "failed"
    stop_path.unlink()
    assert build_replay_verification_report(files)["status"] == "failed"


def _runner(files, client, *, turns=1, resume=False):
    logs = {}
    if resume:
        logs = {"resume_actions": load_jsonl(files.actions_path), "resume_events": load_jsonl(files.events_path)}
    return LlmRunner(seed=123, run_id=files.run_id, players=_players(), openrouter=client,
                     run_files=files, max_turns=turns, event_delay_s=0, **logs)


def test_operator_stop_keeps_paid_invalid_response_without_a_retry(tmp_path):
    files = init_run_files(tmp_path / "runs", "stopped")

    class StoppingClient:
        async def create_chat_completion(self, **kwargs):
            runner.request_stop()
            return OpenRouterResult(True, 200, {"id": "paid", "choices": [], "usage": {"cost": 0.001}},
                                    None, None, "request")

        async def get_generation(self, generation_id):
            pytest.fail("Started a new provider request after stop")

    runner = _runner(files, StoppingClient())
    asyncio.run(runner.run())
    assert not load_jsonl(files.actions_path)
    parsed_path, = files.prompts_dir.glob("*_parsed.json")
    parsed = json.loads(parsed_path.read_text())
    assert not parsed["retry_used"] and not parsed["fallback_used"] and parsed["final_action"] is None
    assert json.loads(files.cost_report_path.read_text())["total_actual_cost"] == 0.001
    assert build_replay_verification_report(files)["status"] == "passed"
    assert not prepare_recovery(files).repairs


@pytest.mark.parametrize("interruption", ["turn_end", "mid_events"])
def test_committed_moves_recover_once_across_a_turn_boundary(tmp_path, monkeypatch, interruption):
    files = init_run_files(tmp_path / "runs", "interrupted")
    first = ScriptedClient("buy_property", "end_turn")
    write_action, write_event = files.write_action, files.write_event

    def interrupt_action(row):
        if row["action"]["action"] == "end_turn":
            raise OSError("Interrupted before appending the committed end_turn")
        write_action(row)

    def interrupt_event(row):
        if row["type"] == "PROPERTY_PURCHASED":
            raise OSError("Interrupted after the response event")
        write_event(row)

    with monkeypatch.context() as patch:
        if interruption == "turn_end":
            patch.setattr(files, "write_action", interrupt_action)
        else:
            patch.setattr(files, "write_event", interrupt_event)
        with pytest.raises(OSError, match="Interrupted"):
            asyncio.run(_runner(files, first, turns=2).run())
    saved = {p: p.read_bytes() for p in (files.run_dir / "calls").glob("*.json")}
    # A crash can strand both a complete temporary receipt and a partial commit.
    # Neither belongs to the recovered game, even beside genuine evidence.
    receipt = json.loads(saved[min(saved)])
    (files.run_dir / "calls" / ".pending.json").write_text(json.dumps({
        **receipt, "call_id": "unpublished", "decision_id": "unpublished",
    }))
    (files.run_dir / "commits" / ".pending.json").write_text("{partial")
    repair_committed_tails(files)
    repair_committed_tails(files)  # A second restart must be harmless.
    if interruption == "turn_end":
        assert load_jsonl(files.events_path)[-1]["type"] == "TURN_ENDED"
    moves = ["buy_property", "end_turn"] * 2
    recovered = ScriptedClient(*moves[first.calls:])
    asyncio.run(_runner(files, recovered, turns=2, resume=True).run())
    assert _completed_run_exists(files.run_dir)
    assert all(p.read_bytes() == data for p, data in saved.items())
    actions = load_jsonl(files.actions_path)
    assert [a["action"]["action"] for a in actions] == moves
    starts = [r["decision_id"] for r in load_jsonl(files.decisions_path) if r["phase"] == "decision_started"]
    assert starts == [a["decision_id"] for a in actions]
    assert first.calls + recovered.calls == json.loads(files.usage_path.read_text())["attempt_count"] == 4


def test_counteroffer_description_matches_executed_cash_properties_and_cards():
    game = Engine(seed=1, run_id="orientation", players=[{"player_id": f"p{i}", "name": f"P{i}"} for i in range(4)])
    recipient, author = game.state.players[:2]
    game.state.board[1].owner_id = author.player_id
    game.state.board[3].owner_id = recipient.player_id
    author.get_out_of_jail_cards = 1
    game._jail_card_sources[author.player_id] = ["CHANCE"]
    offer = TradeExchange(author.player_id, TradeBundle(30, [SPACE_KEY_BY_INDEX[1]], 1),
                          TradeBundle(40, [SPACE_KEY_BY_INDEX[3]], 0))
    # A current snapshot with no retained history must still honor an explicit counterparty author.
    thread = TradeThread("p0", "p1", 20, 1, [], offer, "p0", False)
    snapshot = thread.to_snapshot()
    focus = build_trade_response_decision_focus({"player_id": recipient.player_id, "state": {"trade": snapshot}})
    description = focus["scenario"]["current_offer"]["if_you_accept"]
    assert description["you_give"] == offer.request.to_snapshot()
    assert description["you_receive"] == offer.offer.to_snapshot()
    before = recipient.cash
    game._apply_trade_accept(thread, [])
    assert recipient.cash == before + description["you_receive"]["cash"] - description["you_give"]["cash"]
    assert game.state.board[1].owner_id == recipient.player_id
    assert game.state.board[3].owner_id == author.player_id
    assert recipient.get_out_of_jail_cards == 1 and author.get_out_of_jail_cards == 0


def test_legacy_counter_history_keeps_prompt_normalized_and_fixture_author_consistent():
    from monopoly_arena.fixture_validation import fixture_engine
    game = Engine(seed=1, run_id="counter", players=[{"player_id": f"p{i}", "name": f"P{i}"} for i in range(4)])
    bundle = {"cash": 20, "properties": [], "get_out_of_jail_cards": 0}
    request = {**bundle, "cash": 10}
    initial = game._start_trade(game.state.players[0], {
        "args": {"to_player_id": "p1", "offer": bundle, "request": request}}, [], rolled_double=False)
    del initial["state"]["trade"]["current_offer"]["from_player_id"]
    opening = build_trade_response_decision_focus(initial)["scenario"]["current_offer"]
    assert opening["from_player_id"] == "p0" and opening["if_you_accept"]["you_receive"] == bundle
    for counter_index in range(1, 5):
        author = game.state.players[counter_index % 2]
        decision = game._apply_trade_counter(author, game.state.trade, {"args": {"offer": bundle, "request": request}}, [])
        trade = decision["state"]["trade"]
        del trade["current_offer"]["from_player_id"]
        trade["history"] = trade.pop("history_last_2", trade.get("history", []))
        trade["history"][-1]["unrelated_metadata"] = "must not enter prompt"
        trade["history"].append("invalid history entry")
        focus = build_trade_response_decision_focus(decision)["scenario"]
        assert focus["current_offer"]["from_player_id"] == author.player_id
        assert focus["current_offer"]["if_you_accept"]["you_give"] == request
        assert all(set(row) == {"from_player_id", "offer", "request"} for row in focus["history"])
        assert fixture_engine(decision).state.trade.current_offer.from_player_id == author.player_id


def test_campaign_cost_statistics_exclude_unknown_and_count_it():
    from monopoly_arena.long_campaign import _leaderboard_payload, _statistics_payload, _baseline_comparison_payload
    entries = [{"status": "completed", "seed": i, "summary": {"turn_count": 5},
                "players": [{"actor_id": "a", "total_cost": cost}],
                "run_metrics": {"usage_metrics": {"total_cost": cost}}}
               for i, cost in enumerate([None, 0.0, 2.0])]
    config = {"campaign_id": "cost-test"}
    row = _leaderboard_payload(config, entries)["rows"][0]
    assert row["total_cost"]["count"] == 2
    assert row["average_cost_per_game"] == 1.0
    assert row["unknown_cost_count"] == 1
    stats = _statistics_payload(config, {"run_matrix": entries}, entries)["run_level"]
    assert stats["total_cost"]["count"] == 2 and stats["total_cost"]["mean"] == 1.0
    assert stats["unknown_cost_count"] == 1
    comparison = _baseline_comparison_payload(config, entries, {"rows": [row]})["rows"][0]
    assert comparison["net_worth_per_dollar"] is None
    assert comparison["unknown_cost_count"] == 1


@pytest.mark.parametrize("attempt_count,should_stop", [(0, False), (1, True), (None, True)])
def test_legacy_empty_cost_requires_confirmed_zero_calls(attempt_count, should_stop):
    from monopoly_arena.batch_artifacts import should_stop_for_budget, batch_cost_coverage
    entries = [{"status": "completed", "usage": {"attempt_count": attempt_count, "cost_coverage": "complete"},
                "cost_report": {"total_actual_cost": None}}]
    assert bool(should_stop_for_budget({"cost_budget": 1.0}, entries)) is should_stop
    assert batch_cost_coverage(entries) == ("partial_or_missing" if should_stop else "complete")


def test_seed_intervals_keep_seat_weights_without_replicating_information():
    from math import log, sqrt

    from monopoly_arena.batch_statistics import seed_stats

    seats = [(1, 1), (1, 0), (2, 0)]
    result = seed_stats(seats, binary=True)
    assert result["mean"] == 1 / 3
    assert result["ci95"]["margin"] == pytest.approx(sqrt(log(40) * 5 / 18))
    assert seed_stats(seats * 3, binary=True)["ci95"] == result["ci95"]
    assert seed_stats(seats + [(None, 0)], binary=True)["ci95"] is None
    assert seed_stats([(s, 0) for s in range(50)], binary=True)["ci95"]["upper"] > 0
    # Fifty independent seed means, half 0 and half 2. CR1 standard error = 1/7.
    games = [(s, 2 * (s % 2)) for s in range(50)]
    assert seed_stats(games * 2)["ci95"]["margin"] == pytest.approx(1.96 / 7)
    assert seed_stats(games + [(0, 0)])["ci95"] is None
    assert seed_stats(games + [(50, None)])["ci95"] is None


def test_batch_model_costs_are_counted_once_per_game_and_unknown_stays_unknown(tmp_path):
    from monopoly_arena.batch_artifacts import batch_paths, should_stop_for_budget, write_batch_dynamic_artifacts
    from monopoly_arena.batch_reports import BatchReports
    from monopoly_arena.schema_registry import schema_validator
    entries = []
    failure = {"finding_id": "x", "finding_type": "timeout", "severity": "high", "player_id": "p1",
               "model_id": "m-2026", "failure_taxonomy_version": "legacy", "trace_analyzer_version": "first"}
    for index in range(2):
        run = tmp_path / f"game-{index}"
        run.mkdir()
        (run / "failure_findings.jsonl").write_text(json.dumps(failure) + "\n")
        (run / "trace_findings.jsonl").write_text('{"model_id":"m","finding_type":"trade","severity":"low"}\n')
        group = {"cost": 2.0, "decision_count": 2}
        entries.append({"run_id": run.name, "run_dir": str(run), "run_index": index,
            "status": "completed", "seed": 42, "scorecard": {"scorecard_version": "scorecard_v4", "players": [
            {"player_id": p, "openrouter_model_id": "m", "winner": p == "p1", "final_net_worth_estimate": 1000,
             "decision_count": 3, "valid_first_response_count": int(p == "p1")} for p in ["p1", "p2"]]},
            "usage": {"attempt_count": 1, "cost_coverage": "complete", "by_model": {"m": group}, "totals": {
                "input_tokens": 0 if index == 0 else None, "output_tokens": 0 if index == 0 else None,
                "prompt_tokens": 7, "completion_tokens": 9}},
            "cost_report": {"total_actual_cost": 2.0, "by_model": {"m": group},
                            "known_cost_subtotal": 2.0}})
    paths = batch_paths(tmp_path, "test")
    reports = BatchReports()

    def publish():
        write_batch_dynamic_artifacts(paths=paths, config={"batch_id": "test"}, run_entries=entries, reports=reports,
                                      credits_before={}, credits_after={}, budget_stop_reason=None)
        return (json.loads(paths["leaderboard"].read_text())["rankings"][0],
                json.loads((paths["model_cards_dir"] / "m.json").read_text()),
                json.loads(paths["usage_summary"].read_text()))

    rank, card, summary = publish()
    validator = schema_validator("benchmark_artifact.schema.json#/$defs/modelCard")
    validator.validate(card)
    assert rank["game_count"] == card["full_game_count"] == 2
    assert rank["seat_count"] == card["seat_count"] == 4
    assert rank["seed_count"] == card["seed_count"] == 1
    assert card["usage"]["cost_per_game"] == 2.0
    assert rank["win_rate"] == card["performance"]["win_rate"] == 0.5
    assert rank["win_rate_ci95"] is card["performance"]["win_rate_ci95"] is None
    assert json.loads(paths["statistical_summary"].read_text())["actual_cost"]["ci95"] is None
    assert rank["total_cost"] == card["usage"]["total_cost"] == summary["actual_cost"] == 4.0
    assert summary["cost_report"]["cost_coverage"] == "complete"
    assert summary["cost_report"]["by_model"]["m"]["cost"] == 4.0
    assert card["scoring_version"] == "scorecard_v4" and card["failure_taxonomy_version"] == "legacy"
    assert card["decisions"]["valid_first_response_count"] == 2
    assert card["decisions"]["valid_first_response_rate"] == 0.5
    assert card["behavior"]["failure_taxonomy_counts"] == {"timeout": 2}
    assert json.loads(paths["failure_leaderboard"].read_text())["rankings"][0]["total_failures"] == 2
    top = load_jsonl(paths["top_findings"])
    assert [r["finding_type"] for r in top] == ["timeout", "timeout", "trade", "trade"]
    assert (top[0]["model_id"], top[0]["batch_participant_model_id"]) == ("m-2026", "m")
    by_run = summary["cost_report"]["by_run"]
    assert [by_run[key]["input_tokens"] for key in ("game-0", "game-1")] == [0, 7]
    assert [by_run[key]["output_tokens"] for key in ("game-0", "game-1")] == [0, 9]
    assert not should_stop_for_budget({"cost_budget": 50}, entries)

    entries.append(entries[0])
    with pytest.raises(ValueError, match="repeated batch run ID"):
        publish()
    entries.pop()
    entries[1]["seed"] = 43
    original = entries[1]["usage"]["by_model"].pop("m")
    rank, card, _ = publish()
    validator.validate(card)
    assert card["usage"]["games_with_cost"] == 1
    assert rank["total_cost"] is card["usage"]["cost_per_game"] is card["decisions"]["total_decisions"] is None
    assert card["performance"]["win_rate_ci95"] == rank["win_rate_ci95"] is not None
    entries[1]["usage"]["by_model"]["m"] = original
    # A trailing failed attempt can have a scorecard and a bill. Keep its
    # spending in the budget, outside the completed-game denominator.
    entries[1]["status"] = "failed"
    rank, card, summary = publish()
    assert rank["game_count"] == 1 and card["seat_count"] == 2
    assert card["usage"]["total_cost"] == 2 and summary["actual_cost"] == 4
    entries[1]["status"] = "completed"

    # A refreshed game changes source version and withdraws its cost total.
    entries[1]["cost_report"].update(total_actual_cost=None, known_cost_subtotal=0.75)
    entries[1]["usage"]["by_model"]["m"]["cost"] = None
    path = tmp_path / "game-1/failure_findings.jsonl"
    path.write_text(json.dumps(dict(failure, failure_taxonomy_version="second")) + "\n")
    (path.parent / "review_queue.jsonl").write_text('{"queue_item_id":"human"}\n')
    rank, card, summary = publish()
    assert rank["total_cost"] is None and rank["cost_adjusted_score"] is None
    assert card["usage"]["total_cost"] is None and card["usage"]["cost_per_game"] is None
    assert summary["actual_cost"] is None and summary["cost_report"]["by_model"]["m"]["cost"] is None
    assert summary["cost_report"]["cost_coverage"] == "partial_or_missing"
    assert summary["known_cost_subtotal"] == 2.75
    assert should_stop_for_budget({"cost_budget": 50}, entries)
    assert card["failure_taxonomy_version"] == "mixed"
    assert load_jsonl(paths["review_queue"])[0]["queue_item_id"] == "human"
    assert [s["by_finding_type"] for s in card["behavior"]["failure_sources"]] == [{"timeout": 1}] * 2
    assert not json.loads(paths["failure_leaderboard"].read_text())["rankings"]
    (path.parent / "review_queue.jsonl").write_text('{"queue_item_id":"revised"}\n')
    paths["review_cost_calls"].unlink()
    publish()
    assert paths["review_cost_calls"].read_bytes() == b""
    assert load_jsonl(paths["review_queue"])[0]["queue_item_id"] == "revised"
    path.write_bytes(path.read_bytes() * 2)
    with pytest.raises(ValueError, match="repeated failure"):
        publish()


def _resume_run(files):
    config = json.loads(files.run_config_path.read_text())
    plan = prepare_recovery(files)
    runner = LlmRunner(seed=config["seed"], run_id=files.run_id, players=_players(), openrouter=object(),
                       run_files=files, max_turns=config["max_turns"], event_delay_s=0,
                       baseline_strategies=config["baseline_strategies"],
                       resume_actions=plan.actions, resume_events=plan.events)
    plan.apply()
    asyncio.run(runner.run())


def test_recovered_terminal_run_persists_game_over_snapshot(completed_run):
    files = completed_run
    before = {path.name: path.read_bytes() for path in files.snapshots_dir.glob("*.json")}
    original_logs = {p: p.read_bytes() for p in (files.events_path, files.actions_path)}
    # A terminal commit survives a lost snapshot. Missing launch prices cannot be sampled after play.
    launch = files.run_dir / "launch_pricing_snapshot.json"
    launch.unlink()
    _terminal_snapshot(files).unlink()
    files.write_artifact_manifest()
    assert not _completed_run_exists(files.run_dir)
    _resume_run(files)
    assert not launch.exists()
    assert {p: p.read_bytes() for p in original_logs} == original_logs
    assert _completed_run_exists(files.run_dir)
    after = {path.name: path.read_bytes() for path in files.snapshots_dir.glob("*.json")}
    assert after == before  # Restored exactly; a normal finalization adds no snapshot variants.


def test_refinalizing_does_not_duplicate_a_terminal_snapshot_variant(completed_run):
    """Bankruptcy endings save GAME_OVER as a variant of the turn's earlier canonical state."""
    files = completed_run
    canonical = _terminal_snapshot(files)
    terminal = json.loads(canonical.read_text())
    assert terminal["phase"] == "GAME_OVER"
    earlier = {**terminal, "phase": "AWAITING_DECISION"}
    canonical.write_text(json.dumps(earlier, separators=(",", ":"), ensure_ascii=True))
    files.write_snapshot(terminal)
    before = {path.name: path.read_bytes() for path in files.snapshots_dir.glob("*.json")}
    assert f"{canonical.stem}_snapshot_0001.json" in before
    _resume_run(files)
    assert {path.name: path.read_bytes() for path in files.snapshots_dir.glob("*.json")} == before

    # A conflicting checkpoint would silently change the scorecard's lowest cash.
    terminal["players"][0]["cash"] -= 100
    files.write_snapshot(terminal)
    files.write_artifact_manifest()
    assert not _completed_run_exists(files.run_dir)
    assert build_replay_verification_report(files)["status"] == "failed"
    (files.run_dir / "completion.json").unlink()
    # The terminal commit could restore this resolution, but must not touch a damaged run.
    write_jsonl(files.decisions_path, load_jsonl(files.decisions_path)[:-1])
    original = files.decisions_path.read_bytes()
    with pytest.raises(ValueError, match="terminal snapshot"):
        _resume_run(files)
    assert files.decisions_path.read_bytes() == original


def test_saved_invalid_json_and_successful_retry_resume_without_new_requests(tmp_path, monkeypatch):
    files = init_run_files(tmp_path / "runs", "invalid-json-recovery")
    first = ScriptedClient(OpenRouterResult(False, 200, None, "Invalid JSON response from OpenRouter",
                                             "invalid_json", "request-1", None, "{not json"), "buy_property")

    def fail(*args):
        raise OSError("Interrupted before the action commit")

    with monkeypatch.context() as patch:
        patch.setattr("monopoly_arena.llm_runner.write_commit", fail)
        with pytest.raises(OSError, match="Interrupted"):
            asyncio.run(_runner(files, first).run())
    assert first.calls == 2 and not load_jsonl(files.actions_path)
    saved = {path: path.read_bytes() for path in (files.run_dir / "calls").glob("*.json")}
    assert len(saved) == 2
    recovered = ScriptedClient("end_turn")
    asyncio.run(_runner(files, recovered, resume=True).run())
    assert _completed_run_exists(files.run_dir)
    assert all(path.read_bytes() == data for path, data in saved.items())
    rows = load_jsonl(files.decisions_path)
    assert [r["phase"] for r in rows] == ["decision_started", "decision_resolved"] * 2
    assert rows[1]["retry_used"] and not rows[1]["fallback_used"]
    assert recovered.calls == 1
