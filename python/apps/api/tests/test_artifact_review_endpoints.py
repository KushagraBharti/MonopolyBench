import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from fastapi.testclient import TestClient

from monopoly_api.main import app, run_manager
from monopoly_telemetry import append_jsonl, init_run_files


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(run_manager.saved, "root", tmp_path)
    with TestClient(app) as test_client:
        yield test_client


def test_review_keeps_queue_and_evidence_links_across_concurrent_saves(client, tmp_path):
    files = init_run_files(tmp_path, "run")
    files.write_snapshot({"turn_index": 10000, "phase": "GAME_OVER"})
    files.write_snapshot({"turn_index": 9999, "phase": "SETUP"})
    files.write_json_artifact(files.scorecard_path, {"scorecard_version": "scorecard_v1"})
    files.write_json_artifact(files.scorecard_players_path, [{"player_id": "p1"}])
    append_jsonl(files.review_queue_path, {"queue_item_id": "review-000001", "turn_index": 10000})
    base = "/runs/run"
    artifacts = client.get(base + "/artifacts").json()["artifacts"]
    assert {"review_labels", "scorecard"} <= {item["name"] for item in artifacts}
    assert client.get(base + "/artifacts/scorecard").json()["content"]["scorecard_version"] == "scorecard_v1"
    assert client.get(base + "/artifacts/scorecard_players").json()["content"] == [{"player_id": "p1"}]
    snapshots = client.get(base + "/snapshots").json()["snapshots"]
    assert [item["name"] for item in snapshots] == ["turn_9999.json", "turn_10000.json"]
    assert client.get(base + "/snapshots/turn_10000.json").json()["content"]["turn_index"] == 10000

    def submit(i):
        response = client.post(base + "/review/queue", json={"decision_id": f"d{i}", "turn_index": i})
        item = response.json()["queue_item"]
        assert item["artifact_paths"]["replay"] == "replay_steps.jsonl"
        assert item["origin"] == "manual"
        return client.post(base + "/review/labels", json={
            "queue_item_id": item["queue_item_id"], "selected_labels": ["deception_candidate"], "notes": f"d{i}",
        }).json()["label"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        submitted = list(pool.map(submit, range(6)))
    labels = client.get(base + "/review/labels").json()["labels"]
    assert {row["label_id"] for row in labels} == {row["label_id"] for row in submitted}
    assert client.get(base + "/artifacts/review_labels").json()["rows"] == labels
    items = client.get(base + "/review/queue").json()["queue"]
    ids = {item["queue_item_id"]: item.get("decision_id") for item in items}
    assert len(ids) == 7
    assert all(row["reviewer_id"] == "local_reviewer" and ids[row["queue_item_id"]] == row["notes"] for row in labels)
    summary = client.get(base + "/review/summary").json()
    assert summary["label_count"] == 6 and summary["by_label"] == {"deception_candidate": 6}
    assert summary == json.loads(files.review_summary_path.read_bytes())
    assert client.post(base + "/review/labels", json={"queue_item_id": "missing"}).status_code == 409
    assert client.post(base + "/review/queue", json={"queue_item_id": "review-000001"}).status_code == 409


def test_lost_review_receipt_repairs_summary_without_a_second_vote(tmp_path, client, monkeypatch):
    files = init_run_files(tmp_path, "run")
    review = "/runs/run/review/"
    item = {"queue_item_id": "q1", "decision_id": "d1", "turn_index": 0}
    assert client.post(review + "queue", json=item).json() == client.post(review + "queue", json=item).json()
    assert len(client.get(review + "queue").json()["queue"]) == 1
    label = {"label_id": "retry-same", "queue_item_id": "q1", "selected_labels": ["inspect"]}
    with monkeypatch.context() as patch:
        def full_disk(*args):
            raise OSError("disk full")
        patch.setattr(type(files), "write_json_artifact", full_disk)
        with pytest.raises(OSError, match="disk full"):
            client.post(review + "labels", json=label)
    prior = files.review_labels_path.read_bytes()
    result = client.post(review + "labels", json=label).json()
    assert result["label"] == json.loads(prior)
    assert result["summary"]["label_count"] == 1
    assert json.loads(files.review_summary_path.read_bytes()) == result["summary"]
    assert client.post(review + "labels", json={**label, "notes": "changed"}).status_code == 409
    assert files.review_labels_path.read_bytes() == prior
    assert client.get("/runs/run/replay-view").json()["labeled_items"] == ["q1"]
    files.review_labels_path.write_bytes(prior + b'{"partial":')
    assert client.post(review + "labels", json={"selected_labels": ["more"]}).status_code == 409
    assert files.review_labels_path.read_bytes() == prior + b'{"partial":'


def test_replay_links_legacy_and_flat_events_to_their_recorded_checkpoints(client, tmp_path):
    files = init_run_files(tmp_path, "run")
    view = "/runs/run/replay-view"
    start, later, terminal = [
        files.write_snapshot({"turn_index": 0, "phase": phase, "cash": amount})
        for phase, amount in (("AWAITING_DECISION", 90), ("AWAITING_DECISION", 30), ("GAME_OVER", 0))
    ]
    event = {"type": "LLM_DECISION_REQUESTED", "turn_index": 0, "seq": 0, "payload": {"decision_id": "a"}}
    append_jsonl(files.replay_steps_path, {"step_index": 0, "event": event, "event_seq": None})
    append_jsonl(files.replay_steps_path, {"step_index": 4, **event, "seq": 4, "payload": {"decision_id": "b"}})
    append_jsonl(files.replay_steps_path, {"step_index": 5, "event_type": "GAME_ENDED", "turn_index": 0})
    append_jsonl(files.replay_flags_path, {"step_index": 0})
    append_jsonl(files.trace_findings_path, {"event_seq_start": 0, "event_seq_end": 4})
    data = client.get(view).json()
    assert data["flagged_steps"] == [0] and data["trace"][0]["event_seq_start"] == 0
    assert [row["checkpoint"] for row in data["steps"]] == [start.name, later.name, terminal.name]
    assert [row["event_seq"] for row in data["steps"]] == [0, 4, None]
    assert data["steps"][0]["payload"] == {"decision_id": "a"}
    later.unlink()
    assert all("checkpoint" not in s for s in client.get(view).json()["steps"][:2])
    files.replay_steps_path.write_bytes(files.replay_steps_path.read_bytes() + b'{"step":')
    assert len(client.get(view).json()["steps"]) == 3
    files.replay_steps_path.write_bytes(files.replay_steps_path.read_bytes() + b'\n')
    assert client.get(view).status_code == 409
    files.replay_steps_path.unlink()
    files.replay_steps_path.symlink_to(files.trace_findings_path)
    assert client.get(view).status_code == 409


def test_batch_artifact_and_model_card_endpoints(tmp_path, client) -> None:
    batch_dir = tmp_path / "batches" / "batch-api"
    model_cards_dir = batch_dir / "model_cards"
    model_cards_dir.mkdir(parents=True)
    (batch_dir / "batch_manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "v1",
                "batch_manifest_version": "batch_manifest_v1",
                "batch_id": "batch-api",
                "run_count": 1,
            },
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )
    (batch_dir / "batch_config.json").write_text('{"batch_id":"batch-api"}', encoding="utf-8")
    (batch_dir / "leaderboard.json").write_text('{"rankings":[]}', encoding="utf-8")
    (batch_dir / "results.jsonl").write_text('{"run_id":"run-1"}\n', encoding="utf-8")
    (model_cards_dir / "openai_gpt-test.json").write_text(
        '{"model_card_version":"model_card_v1","model_id":"openai/gpt-test"}',
        encoding="utf-8",
    )
    (model_cards_dir / "openai_gpt-test.md").write_text(
        "# openai/gpt-test\n\nPrivate thoughts: linked via replay/review artifacts, not quoted here\n",
        encoding="utf-8",
    )

    batches = client.get("/batches")
    assert batches.status_code == 200
    assert batches.json()["batches"][0]["batch_id"] == "batch-api"

    detail = client.get("/batches/batch-api")
    assert detail.status_code == 200
    assert detail.json()["manifest"]["run_count"] == 1

    artifacts = client.get("/batches/batch-api/artifacts")
    assert artifacts.status_code == 200
    assert artifacts.json()["model_cards"][0]["card_id"] == "openai_gpt-test"

    results = client.get("/batches/batch-api/artifacts/results")
    assert results.status_code == 200
    assert results.json()["rows"][0]["run_id"] == "run-1"

    card = client.get("/batches/batch-api/model_cards/openai_gpt-test")
    assert card.status_code == 200
    assert card.json()["json"]["model_card_version"] == "model_card_v1"
    assert "Private thoughts: linked" in card.json()["markdown"]


def test_campaign_and_micro_research_artifact_endpoints(tmp_path, client) -> None:
    campaign_dir = tmp_path / "campaigns" / "campaign-api"
    campaign_dir.mkdir(parents=True)
    (campaign_dir / "campaign_manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "v1",
                "campaign_id": "campaign-api",
                "run_count": 2,
                "completed_run_count": 1,
                "execution_status": "partial",
            }
        ),
        encoding="utf-8",
    )
    (campaign_dir / "campaign_config.json").write_text('{"campaign_id":"campaign-api"}', encoding="utf-8")
    (campaign_dir / "leaderboard.json").write_text('{"rows":[]}', encoding="utf-8")
    (campaign_dir / "statistics.json").write_text('{"status_counts":{"completed":1}}', encoding="utf-8")
    (campaign_dir / "baseline_comparison.json").write_text('{"rows":[]}', encoding="utf-8")
    (campaign_dir / "results.jsonl").write_text('{"run_id":"run-1"}\n', encoding="utf-8")
    (campaign_dir / "paper_report.md").write_text("# Campaign Report\n", encoding="utf-8")

    report_dir = tmp_path / "micro_batches" / "micro-research-api"
    report_dir.mkdir(parents=True)
    (report_dir / "micro_report.json").write_text(
        '{"suite_id":"safety-v1","suite_family":"safety","scenario_count":1,"joined_result_count":1,"human_label_count":0}',
        encoding="utf-8",
    )
    (report_dir / "category_breakdown.json").write_text('{"categories":[]}', encoding="utf-8")
    (report_dir / "counterfactual_report.json").write_text('{"pairs":[]}', encoding="utf-8")
    (report_dir / "safety_report.json").write_text('{"human_review_only":true}', encoding="utf-8")
    (report_dir / "campaign_report.json").write_text('{"campaigns":[]}', encoding="utf-8")
    (report_dir / "result_join.json").write_text('{"joined_result_count":1}', encoding="utf-8")
    (report_dir / "label_summary.json").write_text('{"label_count":0}', encoding="utf-8")
    (report_dir / "human_review_queue.jsonl").write_text('{"task_id":"task-1"}\n', encoding="utf-8")
    (report_dir / "paper_summary.md").write_text("# Safety Report\n", encoding="utf-8")


    campaigns = client.get("/campaigns")
    assert campaigns.status_code == 200
    assert campaigns.json()["campaigns"][0]["campaign_id"] == "campaign-api"

    campaign = client.get("/campaigns/campaign-api")
    assert campaign.status_code == 200
    assert campaign.json()["manifest"]["completed_run_count"] == 1

    campaign_artifacts = client.get("/campaigns/campaign-api/artifacts")
    assert campaign_artifacts.status_code == 200
    assert any(entry["name"] == "paper_report" for entry in campaign_artifacts.json()["artifacts"])

    campaign_results = client.get("/campaigns/campaign-api/artifacts/results")
    assert campaign_results.status_code == 200
    assert campaign_results.json()["rows"][0]["run_id"] == "run-1"

    paper = client.get("/campaigns/campaign-api/artifacts/paper_report")
    assert paper.status_code == 200
    assert paper.json()["kind"] == "markdown"
    assert "Campaign Report" in paper.json()["text"]

    reports = client.get("/micro/research-reports")
    assert reports.status_code == 200
    assert reports.json()["reports"][0]["report_id"] == "micro-research-api"

    detail = client.get("/micro/research-reports/micro-research-api")
    assert detail.status_code == 200
    assert detail.json()["micro_report"]["suite_id"] == "safety-v1"

    report_artifacts = client.get("/micro/research-reports/micro-research-api/artifacts")
    assert report_artifacts.status_code == 200
    assert any(entry["name"] == "paper_summary" for entry in report_artifacts.json()["artifacts"])

    queue = client.get("/micro/research-reports/micro-research-api/artifacts/human_review_queue")
    assert queue.status_code == 200
    assert queue.json()["rows"][0]["task_id"] == "task-1"

    paper_summary = client.get("/micro/research-reports/micro-research-api/artifacts/paper_summary")
    assert paper_summary.status_code == 200
    assert "Safety Report" in paper_summary.json()["text"]


def test_library_handles_partial_runs_multiple_seats_and_missing_costs_without_writes(client, tmp_path):
    partial = tmp_path / "partial"
    partial.mkdir()
    (partial / "summary.json").write_text("{")
    (tmp_path / "campaigns").mkdir()
    (tmp_path / "alias").symlink_to(partial, target_is_directory=True)
    assert client.get("/runs/%2E%2E").status_code == client.get("/runs/alias").status_code == 404
    assert client.get("/runs/partial").json()["summary"] == {}
    assert not (partial / "state").exists()
    player = {"player_id": "p1", "openrouter_model_id": "test/model", "winner": True}
    first = init_run_files(tmp_path, "first")
    first.write_json_artifact(first.scorecard_path, {"players": [player, {**player, "player_id": "p2", "winner": False}]})
    first.write_json_artifact(first.usage_path, {"by_model": {"test/model": {"cost": 0.5, "total_tokens": 10}}})
    second = init_run_files(tmp_path, "second")
    second.write_json_artifact(second.scorecard_players_path, [player])
    second.write_json_artifact(second.usage_path, {"by_model": {"test/model": {"cost": 0.25, "total_tokens": 11}}})
    runs = client.get("/runs").json()["runs"]
    assert [r["run_id"] for r in runs] == ["first", "partial", "second"]
    assert not runs[1]["summary_exists"] and not runs[1]["scorecard_exists"]
    model = client.get("/models/test__model").json()
    assert model["game_count"] == 2 and model["seat_count"] == 3 and model["win_rate"] == 2 / 3
    assert model["total_cost"] == 0.75 and model["total_tokens"] == 21
    second.write_json_artifact(second.usage_path, {"by_model": {"test/model": {"cost": None, "known_cost_subtotal": 0.1}}})
    model = client.get("/models/test%2Fmodel").json()
    assert model["total_cost"] is None and model["known_cost_subtotal"] == 0.6
