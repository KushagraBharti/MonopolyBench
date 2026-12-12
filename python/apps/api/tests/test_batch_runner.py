import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from runner_scripts import tool

from monopoly_arena import OpenRouterResult
from monopoly_arena.batch_artifacts import batch_costs, should_stop_for_budget
from monopoly_arena.batch_run import run_batch
from monopoly_arena.paths import default_players_config_path
from monopoly_telemetry.writer_jsonl import read_jsonl_strict


class DeterministicOpenRouter:
    def __init__(self, prices=(0.0,), *, tokens=(10,)):
        self.calls = 0
        self.routes = []
        self.prices = prices
        self.tokens = tokens

    async def create_chat_completion(self, *, tools, **kwargs):
        self.routes.append((kwargs["model"], kwargs.get("provider"), kwargs.get("reasoning")))
        legal = [item["function"]["name"] for item in tools]
        preferred = ("buy_property", "start_auction", "end_turn", "reject_trade")
        action_name = next((name for name in preferred if name in legal), legal[0])
        price = self.prices[min(self.calls, len(self.prices) - 1)]
        tokens = self.tokens[min(self.calls, len(self.tokens) - 1)]
        self.calls += 1
        payload = {
            "id": f"resp-{self.calls}",
            "usage": {"cost": price, "total_tokens": tokens},
            "choices": [{"message": {"tool_calls": [tool(action_name, private_thought="batch-private-note")]}}],
        }
        return OpenRouterResult(True, 200, payload, None, None, f"req-{self.calls}")


def no_client():
    pytest.fail("Unexpected provider client")


def assert_batch_inventory(directory: Path) -> set[str]:
    files = json.loads((directory / "artifact_manifest.json").read_text())["artifacts"]
    listed = {item["relative_path"] for item in files if item["exists"]}
    assert listed == {str(path.relative_to(directory)) for path in directory.rglob("*")
                      if path.is_file() and path.name != "artifact_manifest.json"}
    for item in files:
        if item["exists"]:
            data = (directory / item["relative_path"]).read_bytes()
            assert (item["bytes"], item["sha256"]) == (len(data), hashlib.sha256(data).hexdigest())
    return listed


def test_batch_runner_writes_index_and_resumes_without_charging_twice(tmp_path: Path) -> None:
    config = {"batch_id": "batch-test", "seeds": [11, 12], "seat_permutation": "latin_square",
              "batch_seed": 0, "max_turns": 2, "max_trade_exchanges": 4, "max_auction_actions": 8}
    client = DeterministicOpenRouter()
    index_path = asyncio.run(run_batch(config, runs_dir=tmp_path, openrouter_factory=lambda: client))
    assert client.calls > 0
    before = index_path.read_bytes()
    asyncio.run(run_batch(config, runs_dir=tmp_path, openrouter_factory=no_client))
    assert index_path.read_bytes() == before
    batch_dir = tmp_path / "batches" / "batch-test"
    assert index_path == batch_dir / "run_index.jsonl"
    inventory = assert_batch_inventory(batch_dir)
    assert {"batch_manifest.json", "model_config.json", "results.jsonl", "scorecard_summary.json",
            "statistical_summary.json", "trace_summary.json", "failure_summary.json", "cost_report.json",
            "token_report.json", "review_cost_calls.jsonl", "budget_report.json", "review_queue.jsonl"} <= inventory

    def report(name):
        return json.loads((batch_dir / name).read_bytes())

    assert report("seed_manifest.json")["batch_seed"] == 0
    saved = report("batch_config.json")
    assert config.items() <= saved.items()
    entries = read_jsonl_strict(index_path)
    assert len(entries) == 2 and entries == report("run_index.json")["runs"]
    seat_manifest = report("seat_manifest.json")
    assert seat_manifest["permutation_mode"] == "latin_square"
    first, second = [[s["player_id"] for s in row["players"]] for row in seat_manifest["assignments"]]
    assert len(set(first)) == 4 and second == first[1:] + first[:1]
    assert report("model_pricing_snapshot.json")["status"] == "unavailable"
    experiment = report("experiment_manifest.json")
    assert experiment["gateway"] == "openrouter" and not experiment["max_token_policy"]["max_tokens_set"]
    review = report("review_cost_aggregate.json")
    assert review["batch_id"] == "batch-test" and review["call_count"] == client.calls
    assert review["by_model"]
    for entry in entries:
        assert entry["status"] == "completed"
        run_dir = Path(entry["run_dir"])
        summary = json.loads((run_dir / "summary.json").read_bytes())
        assert {"players", "decision_stats", "property_acquisition_timeline"} <= summary.keys()
        seats = json.loads((run_dir / "seat_assignment.json").read_bytes())
        assert seats["batch_id"] == "batch-test" and seats["permutation_mode"] == "latin_square"
        assert {"scorecard", "usage", "replay_report", "state_replay_report", "artifact_replay_report",
                "trace_summary", "failure_summary"} <= {p.stem for p in run_dir.glob("*.json")}

    replay = report("replay_report.json")
    assert replay["state_status_counts"] == replay["artifact_status_counts"] == {"passed": 2}
    leaderboard = report("leaderboard.json")
    assert leaderboard["ranking_modes"]["primary"] == "winner_then_average_final_net_worth"
    assert leaderboard["rankings"]
    model_card_paths = sorted((batch_dir / "model_cards").glob("*.json"))
    assert model_card_paths
    model_card = json.loads(model_card_paths[0].read_text(encoding="utf-8"))
    assert model_card["model_card_version"] == "model_card_v1"
    assert model_card["prompt_pipeline"]["status"] == "unchanged"
    for path in model_card_paths:
        assert "batch-private-note" not in path.with_suffix(".md").read_text(encoding="utf-8")

    # The last run can finish just before the derived index is published.
    index = batch_dir / "run_index.json"
    index.unlink()
    index_path.unlink()
    with pytest.raises(ValueError, match="plan"):
        asyncio.run(run_batch({**saved, "max_auction_actions": 200}, openrouter_factory=no_client))
    assert report("batch_config.json") == saved
    # Legacy v1 configs omitted both limits. The original seat manifest still has them.
    legacy = {k: v for k, v in saved.items() if k not in {"max_auction_actions", "max_trade_exchanges"}}
    (batch_dir / "batch_config.json").write_text(json.dumps(legacy))
    asyncio.run(run_batch(legacy, openrouter_factory=no_client))
    assert report("batch_config.json") == saved
    assert index_path.read_bytes() == before
    marker = run_dir / "completion.json"
    marker.unlink()
    for indexed in (True, False):
        if not indexed:
            index.unlink()
        with pytest.raises(ValueError, match="incomplete"):
            asyncio.run(run_batch(config, runs_dir=tmp_path, openrouter_factory=no_client))
        assert not marker.exists() and index_path.read_bytes() == before
    index.write_text("{")
    with pytest.raises(ValueError):
        asyncio.run(run_batch(config, runs_dir=tmp_path, openrouter_factory=no_client))
    assert index.read_text() == "{"


@pytest.mark.parametrize("budget_policy,expected_runs", [("stop_immediately", 1), ("report_only", 2)])
def test_batch_failure_continuation_obeys_unknown_cost_budget_guard(tmp_path: Path, budget_policy, expected_runs) -> None:
    class FailingOpenRouter:
        async def create_chat_completion(self, **kwargs):
            raise RuntimeError("scripted batch failure")

    config = {"seeds": [21, 22], "continue_on_failure": True, "budget_policy": budget_policy, "max_turns": 2}
    index_path = asyncio.run(run_batch(config, runs_dir=tmp_path, openrouter_factory=FailingOpenRouter))
    rows = read_jsonl_strict(index_path)
    assert len(rows) == expected_runs
    assert {row["status"] for row in rows} == {"failed"}
    assert all("scripted batch failure" in row["error"] for row in rows)
    batch_dir = index_path.parent
    manifest = json.loads((batch_dir / "batch_manifest.json").read_text(encoding="utf-8"))
    assert manifest["run_count"] == expected_runs
    assert [run["status"] for run in manifest["runs"]] == ["failed"] * expected_runs
    results = read_jsonl_strict(batch_dir / "results.jsonl")
    assert [row["status"] for row in results] == ["failed"] * expected_runs
    budget = json.loads((batch_dir / "budget_report.json").read_text())
    assert budget["total_actual_cost"] is None
    assert budget["known_cost_subtotal"] == 0
    if budget_policy == "stop_immediately":
        assert budget["stop_reason"] == "incomplete_cost_coverage_cannot_verify_remaining_budget"
    with pytest.raises(ValueError, match="previous game failed"):
        asyncio.run(run_batch({**config, "continue_on_failure": False}, runs_dir=tmp_path, openrouter_factory=no_client))
    assert (batch_dir / "artifact_manifest.json").exists()


def test_batch_budget_preflight_uses_historical_actual_costs() -> None:
    config = {"cost_budget": 1.6, "budget_policy": "stop_immediately"}
    # Legacy baselines reported a null bill even when no calls were made.
    baseline = {"status": "completed", "usage": {"attempt_count": 0, "cost_coverage": "complete"},
                "cost_report": {"total_actual_cost": None}}
    entries = [
        baseline,
        {"cost_report": {"total_actual_cost": 0.6}},
        {"cost_report": {"total_actual_cost": 0.5}},
    ]

    preflight = batch_costs(entries).preflight(config)

    assert preflight["source"] == "historical_max_actual_run_cost"
    assert preflight["cost_coverage"] == "complete"
    assert should_stop_for_budget(config, entries[:2]) is None
    assert preflight["estimated_next_run_cost"] == 0.6
    assert preflight["remaining_budget"] == 0.5
    assert preflight["would_exceed_remaining_budget"] is True
    assert should_stop_for_budget(config, entries) == "remaining_budget_0.5_less_than_historical_max_run_cost_0.6"
    baseline["usage"]["attempt_count"] = 1
    assert should_stop_for_budget(config, entries) == "incomplete_cost_coverage_cannot_verify_remaining_budget"
    del baseline["usage"]["attempt_count"]
    assert should_stop_for_budget(config, entries) == "incomplete_cost_coverage_cannot_verify_remaining_budget"
    for invalid in (False, -1, float("nan"), float("inf"), 10**400):
        malformed = {"cost_report": {"total_actual_cost": invalid, "known_cost_subtotal": invalid}}
        assert should_stop_for_budget(config, [malformed]) == "incomplete_cost_coverage_cannot_verify_remaining_budget"
        with pytest.raises(ValueError, match="cost_budget"):
            should_stop_for_budget({"cost_budget": invalid}, [])


SCENARIOS = [
    "buy-or-auction-vermont-light-blue-tempo-01",
    "buy-or-auction-connecticut-light-blue-low-buffer-02",
    "buy-or-auction-new-york-orange-high-traffic-03",
]


def test_batch_rejects_invalid_caps_and_destinations_before_client_creation(tmp_path, monkeypatch):
    from monopoly_arena.run import main

    monkeypatch.setattr("monopoly_arena.run.OpenRouterClient", no_client)
    for option, value in (("--max-turns", "0"), ("--max-trade-exchanges", "-1"),
                          ("--max-auction-actions", "0"), ("--stop-after-decisions", "-1")):
        with pytest.raises(SystemExit) as error:
            main(["--seed", "1", "--runs-dir", str(tmp_path), option, value])
        assert error.value.code == 2
    base = {"batch_type": "mixed", "seeds": [11], "scenario_ids": SCENARIOS[:1], "model_ids": ["test/model"]}
    for invalid in ("5", False, 1.0, 1.5, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="token_budget"):
            asyncio.run(run_batch({**base, "token_budget": invalid}, runs_dir=tmp_path, openrouter_factory=no_client))
    for invalid in ("micro_sutie", "", None):
        with pytest.raises(ValueError, match="batch_type"):
            asyncio.run(run_batch({**base, "batch_type": invalid}, runs_dir=tmp_path, openrouter_factory=no_client))
    # Check every destination once, then exercise the shared ID rules via the CLI.
    for key in ("batch_id", "output_dir", "full_game_batch_id", "micro_batch_id"):
        with pytest.raises(ValueError, match="ID"):
            asyncio.run(run_batch({**base, key: "../outside"}, runs_dir=tmp_path, openrouter_factory=no_client))
    for bad_id in ("a/b", "a\\b", ".", "..", "", "CON", "a.", "C:out"):
        with pytest.raises(ValueError, match="ID"):
            main(["--seed", "1", "--runs-dir", str(tmp_path), "--run-id", bad_id])
    assert not list(tmp_path.iterdir())


def test_micro_token_cap_distinguishes_zero_missing_and_exact_exhaustion(tmp_path):
    for name, limit, tokens, calls, actual in [
        ("zero", 0, (9,), 0, 0),
        ("exact", 10, (0, 10), 2, 10),
        ("missing", 100, (10, None), 2, None),
    ]:
        config = {"batch_id": name, "batch_type": "micro_suite", "model_ids": ["test/model"],
                  "scenario_ids": SCENARIOS, "token_budget": limit}
        client = DeterministicOpenRouter([0.25], tokens=tokens)
        index = asyncio.run(run_batch(config, runs_dir=tmp_path, openrouter_factory=lambda: client))
        budget = json.loads((index.parent / "budget_report.json").read_text())
        assert_batch_inventory(index.parent)
        assert client.calls == calls and budget["stop_reason"]
        assert budget["actual_tokens"] == actual
        assert budget["known_token_subtotal"] == sum(t for t in tokens[:calls] if t is not None)
        assert budget["token_coverage"] == ("partial_or_missing" if actual is None else "complete")
        assert budget["actual_cost"] == 0.25 * calls


def test_missing_tokens_in_full_game_halt_both_mixed_components(tmp_path):
    config = {"batch_type": "mixed", "seeds": [11, 12], "max_turns": 2,
              "model_ids": ["test/model"], "scenario_ids": SCENARIOS, "token_budget": 1000}
    client = DeterministicOpenRouter([0.125], tokens=(8, None))
    index = asyncio.run(run_batch(config, runs_dir=tmp_path, openrouter_factory=lambda: client))
    full, micro = [Path(row["run_index_jsonl"]) for row in read_jsonl_strict(index)]
    game, = read_jsonl_strict(full)
    usage = game["usage"]
    assert client.calls == usage["attempt_count"] > 1
    assert usage["missing_token_attempt_count"] == client.calls - 1
    assert usage["totals"]["total_tokens"] == 8
    budget = json.loads((full.parent / "budget_report.json").read_text())
    assert budget["total_actual_tokens"] is None and budget["known_token_subtotal"] == 8
    assert budget["total_actual_cost"] == client.calls * 0.125
    assert "incomplete_token" in budget["stop_reason"]
    assert micro.read_text() == ""
    assert "incomplete_token" in json.loads((micro.parent / "budget_report.json").read_text())["stop_reason"]


def test_batch_closes_metadata_client_when_credit_lookup_fails(tmp_path):
    class Client:
        closed = False

        async def get_credits(self):
            raise RuntimeError("credit lookup failed")

        async def aclose(self):
            self.closed = True

    client = Client()
    with pytest.raises(RuntimeError, match="credit lookup"):
        asyncio.run(run_batch({"seeds": [11]}, runs_dir=tmp_path, openrouter_factory=lambda: client))
    assert client.closed


@pytest.mark.parametrize("budget,prices,expected_calls,total", [
    (0, [0.5], 0, 0.0),
    (1, [0.5], 2, 1.0),
    (1, [0.5, None], 2, None),
])
def test_micro_batch_uses_recorded_spend_before_another_scenario(tmp_path, budget, prices, expected_calls, total):
    client = DeterministicOpenRouter(prices)
    config = {"batch_type": "micro_suite", "model_ids": ["test/model"], "scenario_ids": SCENARIOS, "cost_budget": budget}
    index = asyncio.run(run_batch(config, runs_dir=tmp_path, openrouter_factory=lambda: client))
    assert client.calls == expected_calls
    rows = read_jsonl_strict(index)
    assert [row["scenario_id"] for row in rows] == SCENARIOS[:expected_calls]
    cost = json.loads((index.parent / "cost_report.json").read_text())
    tokens = json.loads((index.parent / "token_report.json").read_text())
    report = json.loads((index.parent / "budget_report.json").read_text())
    assert report["stop_reason"]
    assert cost["total_actual_cost"] == tokens["totals"]["cost"] == report["actual_cost"] == total
    assert tokens["totals"]["known_cost_subtotal"] == (0.5 if total is None else total)
    if rows:
        assert cost["by_model"]["test/model"]["cost"] == total
        assert cost["by_run"][rows[0]["run_id"]]["cost"] == 0.5
    if total is None:
        prior = index.read_bytes()
        reused = {**config, "model_ids": ["other/model"]}
        with pytest.raises(FileExistsError):
            asyncio.run(run_batch(reused, runs_dir=tmp_path, openrouter_factory=no_client))
        assert index.read_bytes() == prior


def test_mixed_batch_keeps_full_game_expenses_in_the_shared_cap(tmp_path):
    config = {"batch_type": "mixed", "model_ids": ["test/model"], "scenario_ids": SCENARIOS,
              "cost_budget": 0.5, "seeds": [11], "max_turns": 2, "seat_permutation": " None "}

    class Overlapping(DeterministicOpenRouter):
        checked = False

        async def get_models(self):
            if not self.checked:
                # The full-game part is launching, and no Micro output exists yet.
                competing = {**config, "batch_type": "micro_suite", "batch_id": "batch-micro-suite"}
                with pytest.raises(ValueError, match="active writer"):
                    await run_batch(competing, runs_dir=tmp_path, openrouter_factory=no_client)
                self.checked = True
            return OpenRouterResult(True, 200, {"data": []}, None, None, "models")

    client = Overlapping([0.5])
    index = asyncio.run(run_batch(config, runs_dir=tmp_path, openrouter_factory=lambda: client))
    assert client.checked
    full, micro = [Path(row["run_index_jsonl"]) for row in read_jsonl_strict(index)]
    game, = read_jsonl_strict(full)
    assert game["status"] == "completed"
    assert json.loads((full.parent / "seat_manifest.json").read_text())["permutation_mode"] == "configured_order"
    assert json.loads((Path(game["run_dir"]) / "seat_assignment.json").read_text())["permutation_mode"] == "configured_order"
    for component in (full, micro):
        assert json.loads((component.parent / "batch_config.json").read_text())["seat_permutation"] == "configured_order"
    assert micro.read_text() == ""
    assert json.loads((micro.parent / "budget_report.json").read_text())["stop_reason"]


def test_mixed_batch_screens_all_fixtures_before_spending_on_full_games(tmp_path):
    config = {"batch_type": "mixed", "seeds": [11], "scenario_ids": SCENARIOS[:1], "model_ids": ["test/m"]}
    for override, reason in [
        ({"scenario_ids": [SCENARIOS[0], "unknown-fixture"]}, "Quarantined"),
        ({"model_ids": ["test/m", "test_m"]}, "Model IDs"),
        ({"budget_policy": "stop_immediatly"}, "budget_policy"),
        ({"prompt_condition": "unsupported"}, "prompt_condition"),
    ]:
        with pytest.raises(ValueError, match=reason):
            asyncio.run(run_batch({**config, **override}, runs_dir=tmp_path, openrouter_factory=no_client))
    for override in (
        {"seeds": [11, 1.75]}, {"seeds": [11, True]}, {"seeds": [11, "12"]}, {"batch_seed": False},
        {"matches": 1.25}, {"max_turns": 0}, {"concurrency": 0}, {"seat_permutation": "typo"},
        {"continue_on_failure": "false"}, {"reasoning": "medium"}, {"provider": []},
        {"model_ids": ["test/m", {"id": "test/n", "reasoning": {"effort": "wat"}}]},
        {"models": [{"model_id": "test/m", "provider": {"only": "not-a-list"}}]},
        {"model_ids": [{"model_id": "test/m", "id": "test/n"}]}, {"models": ["test/n"]},
    ):
        with pytest.raises(ValueError):
            asyncio.run(run_batch({**config, **override}, runs_dir=tmp_path, openrouter_factory=no_client))
    assert not list(tmp_path.iterdir())


def test_micro_batch_preserves_explicit_and_players_file_routes_on_disk_and_in_calls(tmp_path):
    players = json.loads(default_players_config_path().read_text())["players"]
    for index, row in enumerate(players):
        row["provider"] = {"only": [f"test-{index}"], "allow_fallbacks": False}
    players_path = tmp_path / "players.json"
    players_path.write_text(json.dumps(players))
    explicit = {"openrouter_model_id": "test/model", "provider": {"order": ["first", "second"]},
                "reasoning": {"effort": "high"}}
    for name, selection, expected in (
        ("file", {"players": str(players_path)}, players),
        ("explicit", {"model_ids": ["test/model"], "models": [explicit]}, [explicit]),
        ("default", {"model_ids": ["test/model"], "provider": explicit["provider"],
                     "reasoning": explicit["reasoning"]}, [explicit]),
    ):
        config = {"batch_type": "micro_suite", "batch_id": name, "scenario_ids": SCENARIOS[:1], **selection}
        client = DeterministicOpenRouter()
        index = asyncio.run(run_batch(config, runs_dir=tmp_path, openrouter_factory=lambda: client))
        assert client.routes == [(m["openrouter_model_id"], m["provider"], m["reasoning"]) for m in expected]
        models = json.loads((index.parent / "model_config.json").read_text())["models"]
        assert models == json.loads((index.parent / "batch_config.json").read_text())["models"]
        entries = read_jsonl_strict(index)
        for model, entry, source in zip(models, entries, expected, strict=True):
            summary = json.loads((Path(entry["run_dir"]) / "summary.json").read_text())
            assert model["provider"] == entry["provider"] == source["provider"]
            assert entry["result"]["model"]["provider"] == summary["player"]["provider"] == source["provider"]


def test_failed_micro_scenario_without_usage_records_unknown_spend_before_raising(tmp_path):
    config = {"batch_type": "micro_suite", "model_ids": ["test/model"], "scenario_ids": SCENARIOS}

    def fail_during_setup():
        raise RuntimeError("client setup failed")

    clients = iter([object, fail_during_setup])
    with pytest.raises(RuntimeError, match="client setup failed"):
        asyncio.run(run_batch(config, runs_dir=tmp_path, openrouter_factory=lambda: next(clients)()))
    batch = tmp_path / "batches" / "batch"
    assert json.loads((batch / "run_index.jsonl").read_text())["status"] == "failed"
    report = json.loads((batch / "budget_report.json").read_text())
    assert report["actual_cost"] is None
    assert report["stop_reason"] == "incomplete_cost_coverage_cannot_verify_remaining_budget"
