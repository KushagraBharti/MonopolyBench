"""Campaign review/save/start boundaries without providers, supervisors or games."""
import hashlib
import json
import sqlite3

import pytest

from monopoly_arena.cloud_campaign import enqueue_cells, run_config
from monopoly_arena.execution_policy import MODELS
from monopoly_arena.job_store import encode
from monopoly_arena.research_registry import research_dir
from monopoly_arena.schema_registry import schema_validator
from monopoly_telemetry.export import unpack_verified


def validate(value, definition):
    schema_validator("cloud.schema.json#/$defs/" + definition).validate(value)


def prepare(client, *, summary=False, **overrides):
    settings = {"name": "Four full games", "seed_blocks": 1, "concurrency": 4, **overrides}
    return client.post("/api/campaigns/prepare", params={"summary": summary}, json=settings).raise_for_status().json()


def save(client, prepared, key="save-test-key", *, summary=False):
    body = {"preparation_id": prepared["preparation_id"], "idempotency_key": key}
    return client.post("/api/campaigns/create", params={"summary": summary}, json=body)


def campaign_path(client, *, key="save-test-key", **settings):
    review = prepare(client, summary=True, **settings)
    frozen = save(client, review, key=key, summary=True).raise_for_status().json()
    return f"/api/campaigns/{frozen['campaign_id']}"


def test_prepare_save_export_preserve_review_and_do_not_start(setup_client, tmp_path):
    client, store, _ = setup_client
    prepared = prepare(client, seed_blocks=2, concurrency=8)
    validate(prepared, "campaignPreparation")
    assert prepared["readiness"]["can_start"]
    assert len(prepared["cells"]) == 8 and not store.rows("SELECT * FROM campaigns")
    draw = prepared["config"]["research_freeze"]["seed_draw"]["content"]
    # Empty databases still reserve zero, previously published blocks, and
    # pilots that are archived outside the packaged campaign registry.
    assert {0, 73001, 73002, 751774554, 2506298840, 2573692901, 2766649504, 3648314310} <= set(draw["excluded_seeds"])
    entropy = bytes.fromhex(draw["entropy_hex"])
    assert hashlib.sha256(entropy).hexdigest() == draw["entropy_sha256"]
    assert [row["seed"] for row in draw["seeds"]] == prepared["config"]["seeds"]
    for row in draw["seeds"]:
        digest = hashlib.sha256(b"MonopolyBench/outcome-blind-seed-draw/v1\0" + draw["cohort_id"].encode() + b"\0" + entropy + row["draw_counter"].to_bytes(8, "big")).digest()
        assert digest.hex() == row["draw_digest_sha256"]
        assert int.from_bytes(digest[:4], "big") == row["seed"]
        assert row["seed"] not in draw["excluded_seeds"]
        seats = [cell["models_by_seat"] for cell in prepared["cells"] if cell["seed"] == row["seed"]]
        assert len(seats) == 4 and all(set(column) == set(MODELS) for column in zip(*seats, strict=True))
    first = save(client, prepared)
    assert first.status_code == 200, first.text
    frozen = first.json()
    assert frozen["status"] == "frozen" and frozen["config"] == prepared["config"]
    assert frozen["display_name"] == "Four full games"
    summary = client.get("/api/campaigns?summary=true").json()
    assert next(row for row in summary if row["campaign_id"] == frozen["campaign_id"]) == {
        "campaign_id": frozen["campaign_id"], "status": "frozen", "display_name": "Four full games"}
    assert len(frozen["cells"]) == 8 and all(c["job_id"] is None for c in frozen["cells"])
    assert save(client, prepared).json()["config_sha256"] == frozen["config_sha256"]
    with store.admission() as batch:
        enqueue_cells(batch)
    assert not store.rows("SELECT * FROM jobs") and not store.rows("SELECT * FROM calls")
    for actual, expected in zip(frozen["cells"], prepared["cells"], strict=True):
        assert all(actual[k] == expected[k] for k in ["cell_index", "seed", "run_id", "execution_rank"])
        assert json.loads(actual["seat_order_json"]) == expected["models_by_seat"]
    export = client.post(f"/api/campaigns/{frozen['campaign_id']}/export", json={}).json()
    archive = tmp_path / "export.zip"
    archive.write_bytes(client.get(f"/api/exports/{export['export_id']}/download").content)
    unpack_verified(archive, tmp_path / "unpacked")
    evidence = json.loads((tmp_path / "unpacked/campaign.json").read_text())
    assert not evidence["jobs"] and not evidence["calls"]
    assert json.loads(evidence["campaign"]["config_json"]) == prepared["config"]
    manifest = json.loads((tmp_path / "unpacked/freeze_manifest.json").read_text())
    expected = hashlib.sha256((research_dir() / "seed_exclusions.json").read_bytes()).hexdigest()
    assert manifest["registry_sha256"]["seed_exclusions.json"] == expected
    for record in frozen["config"]["research_freeze"].values():
        assert hashlib.sha256(encode(record["content"]).encode()).hexdigest() == record["sha256"]


def test_preparations_reserve_distinct_seeds_and_enforce_bounds(setup_client):
    client, store, _ = setup_client
    store.create_job(run_config(59_735_911, "previous"), kind="single", key="previous")
    a = prepare(client, name="First", seed_blocks=2, summary=True)
    assert len(a["cells"]) == 8
    assert all("content" not in entry for entry in a["config"]["research_freeze"].values())
    b = prepare(client)
    assert not set(a["config"]["seeds"]) & set(b["config"]["seeds"])
    assert {59_735_911, *a["config"]["seeds"]} <= set(b["config"]["research_freeze"]["seed_draw"]["content"]["excluded_seeds"])
    for invalid in [{"seed_blocks": 0}, {"seed_blocks": 21}, {"seed_blocks": True}, {"concurrency": 0}, {"concurrency": 9}, {"concurrency": True}, {"name": ""}, {"models": []}]:
        assert client.post("/api/campaigns/prepare", json={"name": "Test", **invalid}).status_code == 422
    assert client.post("/api/campaigns/prepare", json={"name": "   "}).status_code == 409
    saved = save(client, a, summary=True)
    assert saved.json() == {"campaign_id": a["config"]["campaign_id"]}
    frozen = save(client, a).json()
    assert frozen["config"]["research_freeze"]["run_matrix"]["content"]["cells"] == a["cells"]
    assert save(client, b).status_code == 409


@pytest.mark.parametrize("kind", ["smoke", "single"])
def test_standalone_resume_does_not_require_study_preflight(setup_client, monkeypatch, kind):
    client, store, _ = setup_client
    job = store.create_job(run_config(123, "resume-test", max_turns=5), kind=kind, key="resume-test")
    store.pause(job["job_id"], "operator")
    store.set_state("preflight", {"passed": False})
    monkeypatch.setenv("MB_DEMO", "1")
    response = client.post(f"/api/jobs/{job['job_id']}/resume", json={})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "recovering"


def test_source_change_blocks_save_and_run_without_mutating_campaign(setup_client):
    client, store, identity = setup_client
    a = prepare(client)
    frozen = save(client, a).json()
    b = prepare(client)
    identity.write_text(json.dumps({"git_sha": "new-version", "image_digest": "new-image"}))
    assert save(client, b, "second-test-key").status_code == 409
    before = store.rows("SELECT * FROM campaigns")
    campaign_id = frozen["campaign_id"]
    view = client.get(f"/api/campaigns/{campaign_id}").json()
    assert not view["readiness"]["can_start"]
    assert any("updated" in reason for reason in view["readiness"]["reasons"])
    assert client.post(f"/api/campaigns/{campaign_id}/run", json={}).status_code == 409
    assert store.rows("SELECT * FROM campaigns") == before
    assert not store.rows("SELECT * FROM jobs")


@pytest.mark.parametrize("blocker", ["account_stop", "drain", "stale_preflight", "failed_preflight", "old_build_preflight", "storage", "demo"])
def test_start_rechecks_operational_readiness(setup_client, monkeypatch, blocker):
    client, store, _ = setup_client
    path = campaign_path(client)
    if blocker in {"account_stop", "drain"}:
        store.set_state(blocker, True)
    elif blocker.endswith("_preflight"):
        change = {"stale_preflight": {"created_at": 0}, "failed_preflight": {"passed": False},
                  "old_build_preflight": {"image_digest": "previous"}}[blocker]
        store.set_state("preflight", {**store.state("preflight"), **change})
    elif blocker == "demo":
        monkeypatch.setenv("MB_DEMO", "1")
    else:
        monkeypatch.setenv("MB_DISK_RESERVE_GB", "999999999")
    assert client.post(path + "/run", json={}).status_code == 409
    assert client.get(path).json()["status"] == "frozen"
    assert not store.rows("SELECT * FROM jobs")


def test_explicit_start_is_required_and_repeat_start_is_idempotent(setup_client):
    client, store, _ = setup_client
    path = campaign_path(client)
    assert client.get(path).json()["status"] == "frozen"
    started = client.post(path + "/run", json={}).raise_for_status().json()
    assert started["status"] == "running"
    games = [cell["game"] for cell in started["cells"]]
    assert len(games) == 4 and len({game["job_id"] for game in games}) == 4
    for game in games:
        assert game["status"] == "queued" and game["snapshot_kind"] == "initial_preview"
        assert len(game["snapshot"]["board"]) == 40 and len(game["snapshot"]["players"]) == 4
        assert game["allowed_actions"] == ["pause", "cancel"]
    repeated = client.post(path + "/run", json={}).raise_for_status().json()
    assert repeated["status"] == "running"
    assert [cell["job_id"] for cell in repeated["cells"]] == [game["job_id"] for game in games]
    assert len(store.rows("SELECT * FROM jobs")) == 4
    assert not store.rows("SELECT * FROM commits") and not store.rows("SELECT * FROM calls")


def test_finished_campaign_cannot_be_restarted_or_extended(setup_client):
    client, store, _ = setup_client
    path = campaign_path(client)
    store.execute("UPDATE campaigns SET status='done'")
    assert client.post(path + "/run", json={}).status_code == 409
    assert client.post(path + "/pause", json={}).status_code == 409
    assert client.post(path + "/amend", json={"seeds": [123], "reason": "Extend"}).status_code == 409
    assert client.get(path).json()["status"] == "done"


def test_campaign_and_individual_pause_resume_and_cancel(setup_client):
    client, store, _ = setup_client
    saved = save(client, prepare(client)).json()
    path = f"/api/campaigns/{saved['campaign_id']}"
    cell_index = saved["cells"][0]["cell_index"]
    one = client.post(f"{path}/cells/{cell_index}/start?view=cards", json={}).json()
    assert "config_json" not in one and all("seat_order_json" not in cell for cell in one["cells"])
    assert len(store.rows("SELECT * FROM jobs")) == 1
    assert one["status"] == "frozen"  # starting one does not authorize the other three
    job_id = next(c["job_id"] for c in one["cells"] if c["job_id"])
    assert store.state("individual_start:" + job_id)
    assert client.post(path + "/pause", json={}).status_code == 200
    assert store.job(job_id)["pause_reason"] == "campaign_operator"
    assert not store.state("individual_start:" + job_id)
    store.execute("""CREATE TRIGGER interrupted BEFORE INSERT ON jobs WHEN (SELECT COUNT(*) FROM jobs)=2
                     BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
        client.post(path + "/run", json={})
    store.execute("DROP TRIGGER interrupted")
    assert client.get(path).json()["status"] == "paused"
    assert store.rows("SELECT job_id, status FROM jobs") == [{"job_id": job_id, "status": "paused"}]
    running = client.post(path + "/run?view=cards", json={}).raise_for_status().json()
    assert "config_json" not in running
    assert running == client.get(path + "?view=cards").json()
    assert len(running["cells"]) == 4 and all(c["game"] for c in running["cells"])
    assert len(store.rows("SELECT * FROM jobs")) == 4
    assert store.job(job_id)["status"] == "recovering"
    assert client.post(f"/api/jobs/{job_id}/pause", json={}).status_code == 200
    assert store.job(job_id)["pause_reason"] == "operator"
    assert client.post(path + "/pause", json={}).status_code == 200
    assert client.post(path + "/run", json={}).status_code == 200
    assert store.job(job_id)["status"] == "paused"  # preserve an individual pause
    others = store.rows("SELECT * FROM jobs WHERE job_id!=?", (job_id,))
    assert all(j["status"] == "recovering" for j in others)
    assert client.post(path + "/pause", json={}).status_code == 200
    assert client.post(f"/api/jobs/{job_id}/resume", json={}).status_code == 200
    assert store.state("individual_start:" + job_id)
    assert client.get(path).json()["status"] == "paused"
    cancelled = client.post(path + "/cancel", json={}).json()
    assert cancelled["status"] == "cancelled"
    assert all(j["status"] == "cancelled" for j in store.rows("SELECT * FROM jobs"))
    assert client.post(path + "/run", json={}).status_code == 409
    assert client.post(f"{path}/cells/{cell_index}/start", json={}).status_code == 409
    assert not store.rows("SELECT * FROM calls")


def test_cancel_unstarted_campaign_keeps_records_and_creates_no_jobs(setup_client):
    client, store, _ = setup_client
    saved = save(client, prepare(client)).json()
    path = f"/api/campaigns/{saved['campaign_id']}"
    response = client.post(path + "/cancel", json={})
    assert response.status_code == 200
    assert all(cell["status"] == "cancelled" and not cell["allowed_actions"] for cell in response.json()["cells"])
    assert not store.rows("SELECT * FROM jobs")
    assert response.json()["config_sha256"] == saved["config_sha256"]
    assert client.post(path + "/amend", json={"seeds": [123], "reason": "Extend"}).status_code == 409
    assert client.get(path).json()["cells"] == response.json()["cells"]


@pytest.mark.parametrize("turns,effort", [(None, "high"), (1, "low"), (10_000, "medium")])
def test_single_game_settings_launch_and_initial_board(setup_client, turns, effort):
    client, store, _ = setup_client
    seats = [MODELS[3], MODELS[1], MODELS[3], MODELS[0]]
    settings = {"models": seats, "effort": effort, "max_turns": turns, "cost_budget": 2.5}
    prepared = client.post("/api/games/prepare", json=settings).raise_for_status().json()
    assert not store.rows("SELECT * FROM jobs")
    payload = {"preparation_id": prepared["preparation_id"], "idempotency_key": "single-launch-key"}
    job, = client.post("/api/games", json=payload).raise_for_status().json()
    assert job["kind"] == "single" and job["campaign_id"] is None
    assert [p["openrouter_model_id"] for p in job["config"]["players"]] == seats
    assert job["config"]["max_turns"] == turns and job["config"]["cost_budget"] == 2.5
    assert all(p["reasoning"]["effort"] == effort for p in job["config"]["players"])
    assert len(job["snapshot"]["board"]) == 40 and job["snapshot_kind"] == "initial_preview"
    assert len(store.rows("SELECT * FROM jobs")) == 1 and not store.rows("SELECT * FROM calls")
    assert client.post(f"/api/jobs/{job['job_id']}/resume").status_code == 409


def test_smoke_settings_and_budget_validation(setup_client):
    client, store, _ = setup_client
    for invalid in [{"cost_budget": 0}, {"cost_budget": -1}, {"cost_budget": True}, {"cost_budget": "Infinity"},
                    {"max_turns": 0}, {"max_turns": 10001}, {"models": []}]:
        assert client.post("/api/games/prepare", json=invalid).status_code == 422
    for invalid in [{"count": True}, {"count": 0}, {"count": 21}, {"max_turns": 4}, {"max_turns": 11},
                    {"max_turns": "5"}, {"models": []}, {"cost_budget": False}]:
        assert client.post("/api/smoke/prepare", json=invalid).status_code == 422
    prepared = client.post("/api/smoke/prepare", json={"effort": "low", "max_turns": 10, "count": 2, "cost_budget": 1}).json()
    configs = prepared["configs"]
    assert len(configs) == 2 and all(c["cost_budget"] == 1 and c["max_turns"] == 10 for c in configs)
    assert not store.rows("SELECT * FROM jobs")
    assert client.post("/api/games/prepare", json={"effort": "invalid"}).status_code == 409


def test_shared_campaign_budget_blocks_remaining_starts_and_resume(setup_client):
    client, store, _ = setup_client
    prepared = prepare(client, cost_budget=0.1)
    saved = save(client, prepared).json()
    assert saved["config"]["cost_budget"] == 0.1
    assert saved["config"]["max_turns"] is None
    path = f"/api/campaigns/{saved['campaign_id']}"
    cell = saved["cells"][0]
    one = client.post(f"{path}/cells/{cell['cell_index']}/start", json={}).json()
    job_id = next(c["job_id"] for c in one["cells"] if c["job_id"])
    store.execute("INSERT INTO calls(call_id,job_id,state,total_cost,cost_status) VALUES('spent',?,'responded',0.12,'known')", (job_id,))
    assert not client.get(path).json()["readiness"]["can_start"]
    assert client.post(path + "/run", json={}).status_code == 409
    assert client.post(f"{path}/cells/{saved['cells'][1]['cell_index']}/start").status_code == 409
    assert len(store.rows("SELECT * FROM jobs")) == 1
    assert client.post(f"/api/jobs/{job_id}/pause", json={}).status_code == 200
    assert client.post(f"/api/jobs/{job_id}/resume", json={}).status_code == 409
    from monopoly_arena.campaign_controls import pause_shared_budget
    pause_shared_budget(store, job_id)
    assert client.get(path).json()["status"] == "paused"
