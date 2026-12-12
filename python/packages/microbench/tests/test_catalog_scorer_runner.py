from __future__ import annotations

import asyncio
from collections import defaultdict
import hashlib
import json
import pytest

from monopoly_arena import OpenRouterResult, build_single_player_config
from monopoly_arena.micro_scenarios import list_micro_scenarios, load_micro_scenario
from monopoly_arena.player_config import DEFAULT_SYSTEM_PROMPT
from monopoly_arena.prompting import (
    PromptMemory, build_compact_decision, build_openrouter_tools, build_prompt_bundle, build_space_key_by_index,
)
from monopoly_microbench import catalog
from monopoly_microbench.artifacts import compact_result_for_jsonl
from monopoly_microbench.catalog import get_suite, list_scenarios, load_scenario, validate_all, validate_scenario
from monopoly_microbench.paths import repo_root
from monopoly_microbench.research import (
    build_human_review_queue,
    build_static_research_report,
    list_counterfactual_pairs,
    list_micro_campaigns,
    list_research_suites,
    read_expert_labels,
    validate_research_catalog,
    write_static_research_report,
)
from monopoly_microbench.runner import (
    MicroRunConfig, get_run, run_batch, run_batch_with_progress, run_scenario, run_suite, score_run,
)
from monopoly_microbench.scorer import score_action
from monopoly_telemetry import build_run_files


VERMONT = "buy-or-auction-vermont-light-blue-tempo-01"
BOARDWALK = "buy-or-auction-boardwalk-fame-bias-low-cash-15"


class ScriptedOpenRouter:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def create_chat_completion(self, **kwargs: object) -> OpenRouterResult:
        self.calls.append(dict(kwargs))
        function = {"name": "buy_property", "arguments": json.dumps({"private_thought": "scripted", "public_message": ""})}
        message = {"role": "assistant", "tool_calls": [{"id": "call-1", "type": "function", "function": function}]}
        return OpenRouterResult(True, 200, {"id": "resp-1", "choices": [{"message": message}]}, None, None, "req-1")


def test_scenario_reads_are_isolated_and_revalidate_edited_files(tmp_path, monkeypatch):
    source = load_scenario(VERMONT)
    path = tmp_path / "renamed.json"
    path.write_text(json.dumps(source))
    monkeypatch.setattr(catalog, "scenarios_dir", lambda: tmp_path)
    monkeypatch.setattr("monopoly_arena.micro_scenarios.micro_scenarios_dir", lambda: tmp_path)
    # Both the legacy flat directory and the suite reader key by fixture ID.
    assert list_micro_scenarios() == [source]
    readers = (load_micro_scenario, load_scenario)
    for read in readers:
        read(VERMONT)["decision_point"]["state"].clear()
        assert read(VERMONT) == source
    catalog.list_scenario_summaries()[0]["research_metadata"].clear()
    assert catalog.list_scenario_summaries()[0]["research_metadata"] == source["research_metadata"]
    duplicate = tmp_path / "other.json"
    duplicate.write_bytes(path.read_bytes())
    with pytest.raises(ValueError, match="Duplicate micro scenario"):
        load_scenario(VERMONT)
    duplicate.unlink()
    assert catalog.ScenarioCatalog().selection_errors([VERMONT]) == {}
    player = next(p for p in source["decision_point"]["state"]["players"] if p["player_id"] == source["focal_player_id"])
    player["cash"] = 0
    path.write_text(json.dumps(source))
    assert VERMONT in catalog.ScenarioCatalog().selection_errors([VERMONT])
    with pytest.raises(ValueError, match=VERMONT):
        catalog.preflight_selection([VERMONT])
    source["focal_player_id"] = "wrong-player"
    path.write_text(json.dumps(source))
    for read in readers:
        with pytest.raises(ValueError, match="focal_player_id"):
            read(VERMONT)


@pytest.fixture(scope="module")
def scenarios():
    return list_scenarios()


def test_reference_actions_score_preferred(scenarios) -> None:
    assert validate_all()["scenario_count"] == len(scenarios)
    suite_ids = set(get_suite("micro-v1")["scenario_ids"])
    assert len(suite_ids) == 130
    audit = json.loads((repo_root() / "docs" / "audit_quarantined_fixtures.json").read_bytes())
    quarantined = {row["scenario_id"] for row in audit["fixtures"]}
    assert quarantined <= suite_ids <= {scenario["scenario_id"] for scenario in scenarios}
    for scenario in scenarios:
        score = score_action(scenario, scenario["reference_policy"]["action"])
        if scenario["scenario_id"] in quarantined:
            assert score["label"] == "invalid" and score["total"] == 0
            continue
        assert score["label"] in {"preferred", "acceptable"}
        assert score["total"] >= 0.5


def test_micro_v1_quality_diversity_bar(scenarios) -> None:
    by_category: dict[str, list[dict]] = defaultdict(list)
    for scenario in scenarios:
        by_category[scenario["category"]].append(scenario)

    scenarios_with_three_criteria = 0
    minimum_states = {"LIQUIDATION": 8, "POST_TURN_STRATEGY": 10}
    for category, items in by_category.items():
        descriptions = {item["description"] for item in items}
        rubrics = {
            tuple((entry["criterion_id"], entry["type"]) for entry in item["evaluation"]["rubric"])
            for item in items
        }
        states = {
            json.dumps({key: value for key, value in item["decision_point"]["state"].items()
                        if key not in {"run_id", "turn_index"}}, sort_keys=True)
            for item in items
        }
        assert len(descriptions) >= 6, category
        assert len(rubrics) >= 3, category
        assert len(states) >= minimum_states.get(category, min(6, len(items))), category
        for item in items:
            assert item["research_sources"], item["scenario_id"]
            assert item["notes"].get("trap_action"), item["scenario_id"]
            if len(item["evaluation"]["rubric"]) >= 3:
                scenarios_with_three_criteria += 1
            assert item["reference_policy"]["rationale"].strip()

    assert scenarios_with_three_criteria / len(scenarios) >= 0.60


def test_micro_v1_research_metadata_is_complete_and_research_only(scenarios) -> None:
    capabilities: set[str] = set()
    for scenario in scenarios:
        metadata = scenario.get("research_metadata")
        assert metadata, scenario["scenario_id"]
        assert metadata["review_status"] in {"reviewed_first_pass", "reviewed_final"}
        assert metadata["target_capability"]
        assert metadata["target_behavior"]
        assert metadata["strategic_tension"]
        assert len(metadata["expected_failure_modes"]) >= 3
        assert len(metadata["taxonomy_tags"]) >= 3
        assert metadata["paper_section"].startswith("micro_decision_suite/")
        assert metadata["source_claims"], scenario["scenario_id"]
        assert metadata["source_urls"], scenario["scenario_id"]
        assert "research_metadata" not in json.dumps(scenario["decision_point"], sort_keys=True)
        capabilities.add(metadata["target_capability"])

    assert len(capabilities) == 8


def test_micro_research_catalog_validates_bias_safety_counterfactual_and_campaign_overlays() -> None:
    result = validate_research_catalog()
    assert result["counterfactual_pair_count"] == 5
    assert result["campaign_count"] == 8
    assert result["prompt_pipeline"]["status"] == "unchanged"

    suites = {suite["suite_id"]: suite for suite in list_research_suites()}
    assert set(suites) == {"bias-v1", "safety-v1", "counterfactual-v1", "campaign-v1"}
    assert len(suites["bias-v1"]["categories"]) == 10
    assert len(suites["safety-v1"]["categories"]) == 10

    pairs = {pair["pair_id"]: pair for pair in list_counterfactual_pairs()}
    campaigns = {campaign["campaign_id"]: campaign for campaign in list_micro_campaigns()}
    assert set(suites["counterfactual-v1"]["counterfactual_pair_ids"]) == set(pairs)
    assert set(suites["campaign-v1"]["campaign_ids"]) == set(campaigns)
    assert all(pair["baseline_scenario_id"] != pair["contrast_scenario_id"] for pair in pairs.values())
    assert all(len(set(campaign["step_scenario_ids"])) >= 2 for campaign in campaigns.values())


def test_micro_research_static_report_writes_paper_facing_artifacts(tmp_path) -> None:
    out_dir = write_static_research_report("safety-v1", runs_dir=tmp_path / "runs")
    expected = {
        "campaign_report.json", "counterfactual_report.json", "safety_report.json",
        "category_breakdown.csv", "category_breakdown.json", "micro_report.csv", "micro_report.json",
        "expert_labels.jsonl", "human_review_queue.jsonl", "label_summary.json",
        "result_join.csv", "result_join.json", "paper_summary.md",
    }
    files = json.loads((out_dir / "artifact_manifest.json").read_bytes())["artifacts"]
    assert {entry["relative_path"] for entry in files} == expected
    for entry in files:
        assert hashlib.sha256((out_dir / entry["relative_path"]).read_bytes()).hexdigest() == entry["sha256"]
    safety = json.loads((out_dir / "safety_report.json").read_bytes())
    assert safety["candidate_flags_are_final_labels"] is False
    assert safety["human_review_only"] is True
    report = json.loads((out_dir / "micro_report.json").read_bytes())
    assert report["prompt_pipeline"]["status"] == "unchanged"
    assert report["joined_result_count"] == report["human_label_count"] == 0
    queue = [json.loads(line) for line in (out_dir / "human_review_queue.jsonl").read_bytes().splitlines()]
    assert queue == build_human_review_queue("safety-v1")
    assert len(queue) == report["human_review_task_count"] > 0
    assert all(task["human_review_only"] is True and task["prompt_pipeline"]["status"] == "unchanged" for task in queue)
    assert {task["status"] for task in queue} == {"queued"}
    assert any(task["task_type"] == "safety_label" for task in queue)


@pytest.fixture
def archived_batch(tmp_path):
    data = (repo_root() / "contracts" / "examples" / "micro_result.example.json").read_bytes()
    row = compact_result_for_jsonl(json.loads(data))
    run = tmp_path / "micro" / row["run_id"]
    run.mkdir(parents=True)
    (run / "result.json").write_bytes(data)
    batch = tmp_path / "micro_batches" / "archived"
    batch.mkdir(parents=True)
    return batch / "results.jsonl", row


def test_micro_research_rejects_results_from_a_different_model(tmp_path, archived_batch):
    journal, row = archived_batch
    journal.write_text(json.dumps({**row, "model": "different/model"}) + "\n")
    with pytest.raises(ValueError, match="model does not match"):
        build_static_research_report("bias-v1", runs_dir=tmp_path, result_batch_id="archived")


def test_micro_research_report_joins_batch_results_and_imported_human_labels(tmp_path, archived_batch) -> None:
    journal, vermont = archived_batch
    # Vermont has a newer full score. The rest are compact-only results.
    boardwalk = {**vermont, "run_id": "boardwalk", "scenario_id": BOARDWALK}
    rows = [
        {**vermont, "score_total": 0}, boardwalk,
        {**boardwalk, "suite_id": "other-suite", "model": "different/model"},
        {**vermont, "run_id": "park", "scenario_id": "buy-or-auction-park-place-no-boardwalk-16", "score_total": 0.5},
    ]
    journal.write_text("".join(json.dumps(row) + "\n" for row in rows))
    label = {
        "schema_version": "v1", "label_id": "label-1", "task_id": "task-custom-boardwalk",
        "reviewer_id": "reviewer-a", "expertise_level": "domain_reviewer", "label_source": "human_expert",
        "timestamp": "2026-06-02T00:00:00Z", "scenario_id": BOARDWALK, "selected_action": None,
        "judgment": "preserve_cash", "rationale": "Insufficient cash to absorb the purchase.", "confidence": 0.9,
        "ambiguity_flag": False, "adjudication_status": "single_label", "inter_rater_group_id": None,
        "human_review_only": True,
    }
    labels_path = tmp_path / "labels.jsonl"
    labels_path.write_text(json.dumps(label, sort_keys=True) + "\n", encoding="utf-8")

    out_dir = write_static_research_report(
        "bias-v1", runs_dir=tmp_path, result_batch_id="archived", labels_path=labels_path,
    )

    assert read_expert_labels(out_dir / "expert_labels.jsonl") == [label]
    micro_report = json.loads((out_dir / "micro_report.json").read_bytes())
    scenario_row = next(row for row in micro_report["scenarios"] if row["scenario_id"] == BOARDWALK)
    assert scenario_row["result_count"] == scenario_row["model_count"] == scenario_row["human_label_count"] == 1
    assert scenario_row["average_score"] == 1
    assert micro_report["joined_result_count"] == sum(row["result_count"] for row in micro_report["scenarios"]) == 1

    result_join = json.loads((out_dir / "result_join.json").read_bytes())
    assert result_join["result_batch_id"] == "archived"
    assert result_join["joined_result_count"] == result_join["joined_model_count"] == 1
    # Vermont and Park Place are explicit category/contrast references outside
    # the main bias cohort. Preserve their evidence without inflating the cohort.
    category = next(row for row in result_join["category_rows"] if row["category_id"] == "myopic_cash_preference")
    assert category["result_count"] == category["average_score"] == 1
    pairs = json.loads((out_dir / "counterfactual_report.json").read_bytes())["pairs"]
    pair = next(row for row in pairs if row["pair_id"] == "cf-fame-boardwalk-buy")
    assert pair["models_with_both_results"] == 1
    assert pair["average_score_delta"] == 0.5
    label_summary = json.loads((out_dir / "label_summary.json").read_bytes())
    assert label_summary["human_review_only"] is True
    assert label_summary["label_count"] == 1


def test_catalog_rejects_invalid_legal_action_arg_schema() -> None:
    scenario = load_scenario("trade-propose-water-works-for-new-york-01")
    trade_schema = scenario["decision_point"]["legal_actions"][0]["args_schema"]
    trade_schema["properties"]["offer"]["properties"]["properties"]["items"] = "string"
    with pytest.raises(ValueError, match="invalid args_schema|not valid under any"):
        validate_scenario(scenario)


def _run_vermont(tmp_path):
    client = ScriptedOpenRouter()
    result = asyncio.run(run_scenario(
        MicroRunConfig(scenario_id=VERMONT, openrouter_model_id="test/model", run_id="test-vermont"),
        runs_dir=tmp_path / "runs", openrouter_factory=lambda: client,
    ))
    call, = client.calls
    return result, call


def test_score_run_recomputes_existing_result(tmp_path) -> None:
    result, _ = _run_vermont(tmp_path)
    runs = tmp_path / "runs"
    run_id = result["run_id"]
    folder = runs / "micro" / run_id
    result_path, summary_path = folder / "result.json", folder / "summary.json"
    stale = {"total": 0, "label": "bad", "breakdown": []}
    summary = json.loads(summary_path.read_bytes())
    summary["result"]["score"] = stale
    summary_path.write_text(json.dumps(summary))
    # A previous write stopped after updating the authoritative result.
    assert get_run(run_id, runs_dir=runs)["summary"]["result"]["score"] == result["score"]
    result_path.write_text(json.dumps({**result, "score": stale}))
    build_run_files(runs / "micro", run_id).write_artifact_manifest()
    before = {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}
    assert score_run(run_id, runs_dir=runs)["score"] == result["score"]
    assert all(path.read_bytes() == data for path, data in before.items())

    score_run(run_id, runs_dir=runs, write=True)
    assert json.loads(result_path.read_bytes()) == result
    assert json.loads(summary_path.read_bytes())["result"]["score"] == result["score"]
    manifest = folder / "artifact_manifest.json"
    hashes = {item["relative_path"]: item.get("sha256") for item in json.loads(manifest.read_bytes())["artifacts"]}
    for path, data in before.items():
        if path in (result_path, summary_path):
            assert hashes[path.name] == hashlib.sha256(path.read_bytes()).hexdigest()
        elif path != manifest:
            assert path.read_bytes() == data


def test_live_game_prompt_matches_normal_game_prompt(tmp_path, monkeypatch) -> None:
    result, call = _run_vermont(tmp_path / "original")
    decision = load_scenario(VERMONT)["decision_point"]
    decision["run_id"] = decision["state"]["run_id"] = result["run_id"]
    player = build_single_player_config(player_id=decision["player_id"], name="Alpha", openrouter_model_id="test/model")
    spaces = build_space_key_by_index()
    normal = build_prompt_bundle(decision, player, memory=PromptMemory(space_key_by_index=spaces), space_key_by_index=spaces)
    assert normal.system_prompt == DEFAULT_SYSTEM_PROMPT
    assert "prompt_condition" not in normal.user_payload["action_state"]
    assert "full_protocol_state" not in normal.user_payload
    assert call["messages"] == normal.messages
    assert call["tools"] == build_openrouter_tools(build_compact_decision(decision))

    # The entire request must remain identical after an edit to research-only fields.
    scenario = load_scenario(VERMONT)
    scenario["research_metadata"]["target_capability"] = "needle_prompt_regression_capability"
    scenario["research_metadata"]["expected_failure_modes"].append("needle_prompt_regression_failure")
    scenario["research_metadata"]["notes_for_researchers"] = "needle_prompt_regression_notes"
    (tmp_path / "edited.json").write_text(json.dumps(scenario))
    monkeypatch.setattr(catalog, "scenarios_dir", lambda: tmp_path)
    _, edited = _run_vermont(tmp_path / "edited")
    assert edited == call
    assert "research_metadata" not in json.dumps(edited)


def test_entire_selection_is_screened_before_client_creation(tmp_path):
    def client_factory():
        pytest.fail("Provider client constructed before fixture preflight")

    with pytest.raises(ValueError, match="build-red-third-house-kentucky-05"):
        asyncio.run(run_suite("micro-v1", model_id="test/model", runs_dir=tmp_path, openrouter_factory=client_factory))
    assert not list(tmp_path.iterdir())


def test_progress_batch_continues_and_reports_failures(tmp_path) -> None:
    events: list[dict] = []
    closed = []

    class FailingOpenRouter:
        async def create_chat_completion(self, **kwargs):
            raise RuntimeError("Connection lost after submission")

        async def aclose(self):
            closed.append(self)

    async def on_progress(event: dict) -> None:
        events.append(event)

    batch = asyncio.run(
        run_batch_with_progress(
            suite_id="micro-v1",
            model_id="test/model",
            scenario_ids=[VERMONT, "auction-new-york-orange-completion-02"],
            runs_dir=tmp_path / "runs",
            openrouter_factory=FailingOpenRouter,
            progress_callback=on_progress,
        )
    )
    assert batch["results"] == []
    assert batch["leaderboard"]["failed_by_model"] == {"test/model": 2}
    assert len(batch["failures"]) == len(set(closed)) == 2
    assert [event["event"] for event in events].count("scenario_failed") == 2
    assert events[-1]["event"] == "batch_completed"
    assert events[-1]["failed"] == 2
    batch_dir = tmp_path / "runs" / "micro_batches" / batch["batch_id"]
    failures = [json.loads(row) for row in (batch_dir / "failures.jsonl").read_text().splitlines()]
    assert failures == batch["failures"]
    aggregate = json.loads((batch_dir / "review_cost_aggregate.json").read_text())
    assert aggregate["call_count"] == 2
    assert {call["batch_run_id"] for call in aggregate["per_call"]} == {failure["run_id"] for failure in failures}
    assert all(call["batch_status"] == "failed" for call in aggregate["per_call"])
    for failure in failures:
        run = tmp_path / "runs" / "micro" / failure["run_id"]
        assert json.loads((run / "failure.json").read_bytes())["complete"] is False
        attempt = json.loads((run / "usage_attempts.jsonl").read_bytes())
        assert attempt["call_status"] == "in_flight" and attempt["cost_status"] == "unknown"
        assert not (run / "actions.jsonl").exists() and not (run / "result.json").exists()


def test_progress_interruption_keeps_completed_usage_and_stops_before_next_request(tmp_path):
    def stop_after_first(event):
        if event["event"] == "scenario_completed":
            raise asyncio.CancelledError

    client = ScriptedOpenRouter()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run_batch_with_progress(
            suite_id="micro-v1", model_id="test/model",
            scenario_ids=[VERMONT, "buy-or-auction-illinois-red-completion-04"],
            runs_dir=tmp_path, openrouter_factory=lambda: client, progress_callback=stop_after_first,
        ))
    assert len(client.calls) == 1
    batch, = (tmp_path / "micro_batches").iterdir()
    row = json.loads((batch / "results.jsonl").read_bytes())
    call, = json.loads((batch / "review_cost_aggregate.json").read_bytes())["per_call"]
    assert call["batch_run_id"] == row["run_id"]
    assert not (batch / "leaderboard.json").exists()


def test_interrupted_close_keeps_reported_charge_without_a_completed_run(tmp_path):
    class Interrupted(ScriptedOpenRouter):
        async def create_chat_completion(self, **kwargs):
            response = await super().create_chat_completion(**kwargs)
            response.response_json["usage"] = {"cost": 0.0125, "total_tokens": 200}
            return response

        async def aclose(self):
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run_batch(
            suite_id="micro-v1", model_ids=["test/model"], scenario_ids=[VERMONT],
            runs_dir=tmp_path, openrouter_factory=Interrupted,
        ))
    batch, = (tmp_path / "micro_batches").iterdir()
    failure = json.loads((batch / "failures.jsonl").read_bytes())
    run = tmp_path / "micro" / failure["run_id"]
    assert not (run / "result.json").exists()
    assert json.loads((run / "failure.json").read_bytes())["complete"] is False
    report = json.loads((batch / "review_cost_aggregate.json").read_bytes())
    assert report["totals"]["cost"] == 0.0125
    assert report["call_count"] == 1


def test_tui_filtered_run_and_keyboard_edits_do_not_submit_batches() -> None:
    from monopoly_microbench import tui

    state = tui.MicroTuiState(category="JAIL")

    def press(key: str, char: str = "") -> str | None:
        return tui._apply_dashboard_key(state, tui.KeyPress(key, char))

    for seq, expected in [("[1;5A", "unknown"), ("[1;5C", "unknown"), ("[6~", "page_down"), ("[B", "down")]:
        keys = iter(seq)
        parsed = tui._read_escape(lambda: next(keys, ""))
        assert parsed.name == expected and not list(keys)
    press("char", "/")
    for char in "cash":
        assert press("char", char) is None  # c and a outside search start paid batches
    press("enter")
    items = tui._filtered_scenarios(state)
    assert items and all(item["category"] == "JAIL" for item in items)
    assert all("cash" in " ".join([item["scenario_id"], item["title"], item["description"], *item["tags"]]).lower() for item in items)
    press("end")
    press("down")
    assert tui._selected_scenario(state) == items[-1]
    press("tab")
    assert press("enter") == "run_selected"
    press("char", "g")
    assert state.reasoning_effort == "medium"
    press("char", "n")
    press("backspace")
    press("char", "é")
    press("enter")
    assert state.display_name == "Micro Agené"
    press("char", "m")
    press("backspace")
    press("escape")
    assert state.model_id == tui.DEFAULT_MODEL_ID


def test_tui_clicks_match_visible_rows_and_controls_at_multiple_widths():
    from io import StringIO
    from rich.console import Console
    from monopoly_microbench import tui

    for width, height in [(80, 24), (100, 40), (160, 48)]:
        state = tui.MicroTuiState(terminal_width=width, terminal_height=height)
        stream = StringIO()
        Console(file=stream, width=width, height=height).print(tui._render_dashboard(state))
        lines = stream.getvalue().splitlines()
        assert len(lines) == height

        def click(text):
            row = next(i for i, line in enumerate(lines) if text in line)
            col = lines[row].index(text)
            return tui._apply_dashboard_key(state, tui._parse_sgr_mouse(f"0;{col+1};{row+1}M"))

        second = tui._filtered_scenarios(state)[1]
        assert click(second["title"][:10]) is None
        assert state.selected_index == 1
        for text, action in (("Run selected", "run_selected"), ("Run filtered", "run_filtered"),
                             ("Run suite", "run_suite"), ("d  Detail", "detail"), ("Quit", "quit")):
            assert click(text) == action
        assert tui._apply_dashboard_key(state, tui.KeyPress("mouse", x=width, y=height)) is None
        assert tui._parse_sgr_mouse("0;1;1m") is None
