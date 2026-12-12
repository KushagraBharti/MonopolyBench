import json
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from threading import Event

import pytest

from fastapi.testclient import TestClient

from monopoly_api.main import app, run_manager
from monopoly_arena.schema_registry import schema_validator
from monopoly_telemetry import append_jsonl, init_run_files


def validate_view(definition, value):
    schema_validator("archive.schema.json#/$defs/" + definition).validate(value)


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


def test_finalization_cannot_erase_a_concurrent_manual_review(tmp_path, client, monkeypatch):
    from monopoly_api import saved_runs
    from monopoly_telemetry import analysis

    files = init_run_files(tmp_path, "run")
    files.write_event({"run_id": "run", "seq": 0, "turn_index": 1, "event_id": "e0",
                       "type": "GAME_ENDED", "actor": {"player_id": None}, "payload": {"reason": "MAX_TURNS"}})
    legacy = {"queue_item_id": "legacy", "turn_index": 1}
    append_jsonl(files.review_queue_path, legacy)
    url = "/runs/run/review/queue"
    # Upgrading the analyzer must not discard evidence referenced by a human vote.
    earlier = {"origin": "trace_analyzer_v2", "run_id": "run", "queue_item_id": "review-trace-v2-000001"}
    append_jsonl(files.review_queue_path, earlier)
    assert client.post("/runs/run/review/labels", json={
        "queue_item_id": earlier["queue_item_id"], "selected_labels": ["inspect"],
    }).is_success
    item = {"queue_item_id": "mine", "turn_index": 1}
    publishing, resume, submitting = Event(), Event(), Event()
    write, lock = analysis.write_jsonl, saved_runs.review_lock

    def before_replace(path, rows):
        if path == files.review_queue_path:
            publishing.set()
            assert resume.wait(5)
        write(path, rows)

    def before_submit(run):
        submitting.set()
        return lock(run)

    with monkeypatch.context() as patch, ThreadPoolExecutor(2) as pool:
        patch.setattr(analysis, "write_jsonl", before_replace)
        patch.setattr(saved_runs, "review_lock", before_submit)
        final = pool.submit(analysis.write_trace_failure_artifacts, files)
        try:
            assert publishing.wait(5)
            post = pool.submit(client.post, url, json=item)
            assert submitting.wait(5)
            with pytest.raises(FutureTimeout):
                post.result(timeout=0.1)
        finally:
            resume.set()
        final.result()
        receipt = post.result().json()["queue_item"]

    analysis.write_trace_failure_artifacts(files)
    queue = client.get(url).json()["queue"]
    assert queue.count(legacy) == queue.count(receipt) == queue.count(earlier) == 1
    assert client.post(url, json=item).json()["queue_item"] == receipt
    assert client.post(url, json=dict(item, turn_index=2)).status_code == 409
    assert client.post(url, json={"queue_item_id": "review-trace-v3-000007"}).status_code == 409
    assert client.get(url).json()["queue"] == queue
    assert not list(files.run_dir.rglob("*.lock"))

    generated, = [row for row in queue if row.get("origin") == analysis.TRACE_ANALYZER_VERSION]
    assert client.post("/runs/run/review/labels", json={
        "queue_item_id": generated["queue_item_id"], "selected_labels": ["confirmed"],
    }).is_success
    analysis.write_trace_failure_artifacts(files)
    saved = {p: p.read_bytes() for p in (files.review_queue_path, files.review_labels_path, files.trace_findings_path)}
    # A new projection can omit a finding entirely. Keeping only the old
    # queue row would still erase the evidence behind the confirmed label.
    project = analysis.trace_tables

    def without_finding(*args):
        return {**project(*args), "trace_findings": [], "review_queue": []}

    with monkeypatch.context() as patch:
        patch.setattr(analysis, "trace_tables", without_finding)
        with pytest.raises(ValueError, match="different evidence"):
            analysis.write_trace_failure_artifacts(files)
    assert all(path.read_bytes() == data for path, data in saved.items())

    # Same positional finding ID, same turn and player, different underlying event.
    event = json.loads(files.events_path.read_bytes())
    files.events_path.write_text(json.dumps(dict(event, event_id="replacement")) + "\n")
    with pytest.raises(ValueError, match="different evidence"):
        analysis.write_trace_failure_artifacts(files)
    assert all(path.read_bytes() == data for path, data in saved.items())


def test_lost_review_receipt_repairs_summary_without_a_second_vote(tmp_path, client, monkeypatch):
    files = init_run_files(tmp_path, "run")
    review = "/runs/run/review/"
    item = {"queue_item_id": "review-000000", "decision_id": "d1", "turn_index": 0}
    assert client.post(review + "queue", json=item).json() == client.post(review + "queue", json=item).json()
    assert len(client.get(review + "queue").json()["queue"]) == 1
    label = {"label_id": "retry-same", "queue_item_id": item["queue_item_id"], "selected_labels": ["inspect"]}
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
    assert client.get("/runs/run/replay-view").json()["labeled_items"] == [item["queue_item_id"]]
    for suffix in ("labels", "summary"):
        assert client.get(review + suffix).is_success
    # Older finalizers could lose the queue item after a vote had been saved.
    # Neither automatic numbering nor a supplied ID can relink that vote.
    files.review_queue_path.unlink()
    other = {"decision_id": "d2", "turn_index": 1}
    assert client.post(review + "queue", json=other).json()["queue_item"]["queue_item_id"] != item["queue_item_id"]
    assert client.post(review + "queue", json={**item, **other}).status_code == 409
    assert files.review_labels_path.read_bytes() == prior
    files.review_labels_path.write_bytes(prior + b'{"partial":')
    for suffix in ("labels", "summary"):
        assert client.get(review + suffix).status_code == 409
    assert client.post(review + "labels", json={"selected_labels": ["more"]}).status_code == 409
    assert files.review_labels_path.read_bytes() == prior + b'{"partial":'


def test_review_refuses_foreign_or_duplicate_receipts_without_modifying_the_files(client, tmp_path):
    files = init_run_files(tmp_path, "run")
    path = "/runs/run/review/"
    item = {"queue_item_id": "manual", "turn_index": 0}
    label = {"label_id": "vote", "queue_item_id": "manual", "selected_labels": ["inspect"]}
    assert client.post(path + "queue", json=item).is_success
    assert client.post(path + "labels", json=label).is_success
    for suffix, file, body in (("queue", files.review_queue_path, item), ("labels", files.review_labels_path, label)):
        original = file.read_bytes()
        foreign = json.dumps({**json.loads(original), "run_id": "other"}).encode() + b'\n'
        damaged = [foreign, original * 2, original + b'{"partial":']
        if suffix == "labels":
            missing = json.loads(original)
            del missing["selected_labels"]
            damaged.append(json.dumps(missing).encode() + b'\n')
        for bad in damaged:
            file.write_bytes(bad)
            assert client.get(path + suffix).status_code == 409
            assert client.get("/runs/run/replay-view").status_code == 409
            assert client.post(path + suffix, json=body).status_code == 409
            assert client.post(path + "labels", json=label).status_code == 409
            assert client.post(path + "queue", json={"decision_id": "new"}).status_code == 409
            assert file.read_bytes() == bad
        file.write_bytes(original)


def test_replay_links_legacy_and_flat_events_to_their_recorded_checkpoints(client, tmp_path):
    files = init_run_files(tmp_path, "run")
    view = "/runs/run/replay-view"
    start, later, terminal = [
        files.write_snapshot({"turn_index": 0, "phase": phase, "cash": amount})
        for phase, amount in (("AWAITING_DECISION", 90), ("AWAITING_DECISION", 30), ("GAME_OVER", 0))
    ]
    event = {"type": "LLM_DECISION_REQUESTED", "turn_index": 0, "seq": 0, "payload": {"decision_id": "a"}}
    append_jsonl(files.replay_steps_path, {"step_index": 0, "event": event, "event_seq": None})
    append_jsonl(files.replay_steps_path, {"step_index": 1, **event, "seq": 1, "type": "LLM_DECISION_RESPONSE"})
    append_jsonl(files.replay_steps_path, {"step_index": 3, "event_type": "CASH_CHANGED", "seq": 2, "turn_index": 0})
    files.decision_index_path.write_text(json.dumps({"run_id": "run", "decisions": [
        {"decision_id": "a", "event_seq_start": 1, "event_seq_end": 4},
    ]}))
    append_jsonl(files.replay_steps_path, {"step_index": 4, **event, "seq": 4, "payload": {"decision_id": "b"}})
    append_jsonl(files.replay_steps_path, {"step_index": 5, "event_type": "GAME_ENDED", "turn_index": 0})
    append_jsonl(files.replay_flags_path, {"step_index": 0})
    append_jsonl(files.trace_findings_path, {"event_seq_start": 0, "event_seq_end": 4})
    data = client.get(view).json()
    assert data["flagged_steps"] == [0] and data["trace"][0]["event_seq_start"] == 0
    first, response, cash, following, end = data["steps"]
    assert [first["checkpoint"], following["checkpoint"], end["checkpoint"]] == [start.name, later.name, terminal.name]
    assert [row["event_seq"] for row in data["steps"]] == [0, 1, 2, 4, None]
    assert first["payload"] == {"decision_id": "a"}
    assert cash["decision_id"] is None and cash["request_step"] == response["request_step"] == 0
    assert "request_step" not in following
    queued = client.post("/runs/run/review/queue", json={"event_seq": 0, "decision_id": "a"})
    assert queued.json()["queue_item"]["event_seq"] == 0
    assert client.post("/runs/run/review/queue", json={"event_seq": False}).status_code == 422
    files.decision_index_path.write_text(json.dumps({"run_id": "other", "decisions": [
        {"decision_id": "a", "event_seq_start": 1, "event_seq_end": 4},
    ]}))
    assert "request_step" not in client.get(view).json()["steps"][2]
    later.unlink()
    assert all("checkpoint" not in s for s in client.get(view).json()["steps"][:2])
    files.replay_steps_path.write_bytes(files.replay_steps_path.read_bytes() + b'{"step":')
    assert len(client.get(view).json()["steps"]) == 5
    report = {"replay_report_version": "replay_report_v2", "run_id": "run", "status": "passed", "original_event_count": 6}
    files.write_json_artifact(files.replay_report_path, report)
    assert client.get(view).status_code == 409
    files.write_json_artifact(files.replay_report_path, {**report, "status": "failed"})
    assert len(client.get(view).json()["steps"]) == 5
    files.write_json_artifact(files.replay_report_path, {**report, "original_event_count": 5, "run_id": "other"})
    assert client.get(view).status_code == 409
    # Cloud ZIPs use run/ as the folder and keep the original ID in the records.
    (tmp_path / "saved_game_manifest.json").write_text("{}")
    files.write_json_artifact(files.run_config_path, {"run_id": "other"})
    files.write_json_artifact(files.replay_report_path, {"run_id": "other", "status": "failed"})
    files.review_queue_path.unlink()
    restored = client.get(view).json()
    assert restored["run_id"] == "run" and restored["steps"][2]["request_step"] == 0
    start.write_text('{"run_id":"foreign"}')
    assert client.get(f"/runs/run/snapshots/{start.name}").status_code == 409
    (tmp_path / "saved_game_manifest.json").unlink()
    files.replay_report_path.unlink()
    original = files.replay_steps_path.read_bytes()
    files.replay_steps_path.write_bytes(original.replace(b'"event":{', b'"event":{"run_id":"other",', 1))
    assert client.get(view).status_code == 409
    files.replay_steps_path.write_bytes(original)
    files.replay_steps_path.write_bytes(files.replay_steps_path.read_bytes() + b'\n')
    assert client.get(view).status_code == 409
    files.replay_steps_path.unlink()
    files.replay_steps_path.symlink_to(files.trace_findings_path)
    assert client.get(view).status_code == 409


def test_batch_screen_preserves_missing_reports_and_keeps_full_rows_downloadable(tmp_path, client):
    batch = tmp_path / "batches" / "batch-api"
    cards = batch / "model_cards"
    cards.mkdir(parents=True)
    (batch / "batch_manifest.json").write_text('{"run_count":1}')
    (batch / "results.jsonl").write_text('{"run_id":"run-1"}\n')
    (batch / "cost_report.json").write_text('{"known_cost_subtotal":0,"by_model":{"x":{}},"by_run":[{}]}')
    (cards / "model.json").write_text('{"model_id":"test/model"}')
    (cards / "model.md").write_text("# Notes")

    base = "/batches/batch-api"
    assert client.get("/batches").json()["batches"][0]["batch_id"] == "batch-api"
    full = client.get(base).json()
    screen = client.get(base + "?compact=true").json()
    validate_view("batch", screen)
    assert full.items() <= screen.items() and full["manifest"]["run_count"] == 1
    assert client.get(base + "/artifacts").json().items() <= screen.items()
    assert screen["cost_report"] == {"known_cost_subtotal": 0} and screen["token_report"] is None
    assert client.get(base + "/artifacts/cost_report").json()["content"]["by_run"] == [{}]
    assert client.get(base + "/artifacts/results").json()["rows"] == [{"run_id": "run-1"}]
    card_id = screen["model_cards"][0]["card_id"]
    card = client.get(base + "/model_cards/" + card_id).json()
    assert card["json"]["model_id"] == "test/model" and card["markdown"] == "# Notes"


def test_campaign_and_micro_reports_link_their_actual_tables_and_paper(tmp_path, client):
    for folder, root, key, metadata, table, paper in [
        ("campaigns", "campaigns", "campaign", "campaign_manifest", "results", "paper_report"),
        ("micro_batches", "micro/research-reports", "report", "micro_report", "human_review_queue", "paper_summary"),
    ]:
        directory = tmp_path / folder / "study"
        directory.mkdir(parents=True)
        label = {"completed_run_count": 1} if key == "campaign" else {"suite_id": "safety-v1"}
        (directory / f"{metadata}.json").write_text(json.dumps(label))
        (directory / f"{table}.jsonl").write_text(json.dumps({"source": key}) + "\n")
        (directory / f"{paper}.md").write_text("# " + key)

        name, = client.get("/" + root).json()[key + "s"]
        base = "/" + root + "/" + name[key + "_id"]
        assert client.get(base).json()["manifest" if key == "campaign" else metadata] == label
        entries = client.get(base + "/artifacts").json()["artifacts"]
        assert {r["name"] for r in entries if r["exists"]} >= {paper, table}
        assert client.get(base + "/artifacts/" + table).json()["rows"] == [{"source": key}]
        page = client.get(base + "/artifacts/" + paper).json()
        assert page["kind"] == "markdown" and page["text"] == "# " + key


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
    seats = [player, {**player, "player_id": "p2", "winner": False}]
    card = {"players": seats, "decision_rows": [{"value": "x" * 1024}], "event_rows": []}
    first.write_json_artifact(first.scorecard_path, card)
    full = client.get("/runs/first")
    assert full.headers["Content-Encoding"] == "gzip" and full.json()["scorecard"] == card
    raw = client.get("/runs/first", headers={"Accept-Encoding": "gzip;q=0"})
    assert "Content-Encoding" not in raw.headers and raw.json() == full.json()
    screen = client.get("/runs/first?compact=true").json()
    validate_view("run", screen)
    assert screen["scorecard"] == {"players": seats}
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
    summary = client.get("/models/test%2Fmodel?compact=true").json()
    validate_view("model", summary)
    assert summary["runs"][0]["players"] == [{"player_id": "p1", "winner": True}, {"player_id": "p2", "winner": False}]
    assert {k: summary[k] for k in model if k != "runs"} == {k: v for k, v in model.items() if k != "runs"}
    second.write_json_artifact(second.usage_path, {"by_model": {"test/model": {"cost": None, "known_cost_subtotal": 0.1}}})
    model = client.get("/models/test%2Fmodel").json()
    assert model["total_cost"] is None and model["known_cost_subtotal"] == 0.6
