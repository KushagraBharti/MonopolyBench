"""Resume all clears the account stop but keeps operator and campaign holds paused."""
from monopoly_arena.cloud_campaign import run_config
from monopoly_arena.worker import writer_lock

from test_campaign_budget_queries import add_call
from test_campaign_setup import campaign_path, validate


def smoke(store, name, **config):
    job = store.create_job({**run_config(42, name, max_turns=5), **config}, kind="smoke", key=name)
    return job["job_id"]


def campaign_jobs(client, **settings):
    path = campaign_path(client, **settings)
    cells = client.post(path + "/run").raise_for_status().json()["cells"]
    return path, [cell["job_id"] for cell in sorted(cells, key=lambda cell: cell["cell_index"])]


def resume_all(client):
    body = client.post("/api/resume-all").raise_for_status().json()
    validate(body, "resumeAllResult")
    return body, {entry["job_id"]: entry["reasons"] for entry in body["skipped"]}


def test_account_pauses_recover_and_operator_pauses_stay(setup_client):
    client, store, _ = setup_client
    account, operator = smoke(store, "account-paused"), smoke(store, "operator-paused")
    store.pause(account, "account_error", "402")
    store.pause(operator, "operator")
    assert store.state("account_stop")
    assert client.post(f"/api/jobs/{account}/resume").status_code == 409
    assert store.job(account)["status"] == "paused"
    body, skipped = resume_all(client)
    assert store.state("account_stop") is None
    assert store.job(account)["status"] == "recovering"
    assert store.job(operator)["status"] == "paused" and store.job(operator)["pause_reason"] == "operator"
    assert list(skipped) == [operator] and body["waiting_for_worker"] == []
    assert client.get(f"/api/jobs/{operator}").json()["allowed_actions"] == ["resume", "cancel"]


def test_paused_campaign_children_stay_paused_and_resumable(setup_client):
    client, store, _ = setup_client
    path, jobs = campaign_jobs(client)
    account, held = jobs[:2]
    store.pause(account, "account_error", "401")
    assert client.post(path + "/pause", json={}).status_code == 200
    assert store.job(held)["pause_reason"] == "campaign_operator"
    assert store.job(account)["pause_reason"] == "account_error"
    body, skipped = resume_all(client)
    assert store.state("account_stop") is None
    # Neither child becomes an unadmittable 'recovering' job under a paused campaign.
    assert set(skipped) == set(jobs) and body["waiting_for_worker"] == []
    for cell in client.get(path + "?view=cards").json()["cells"]:
        assert cell["job_status"] == "paused" and cell["allowed_actions"] == ["resume", "cancel"]
        assert not store.state("individual_start:" + cell["job_id"])
    assert client.post(f"/api/jobs/{account}/resume", json={}).status_code == 200
    assert store.job(account)["status"] == "recovering" and store.state("individual_start:" + account)
    assert client.post(path + "/run", json={}).status_code == 200
    assert store.job(held)["status"] == "recovering"


def test_running_or_individually_started_campaign_jobs_recover(setup_client):
    client, store, _ = setup_client
    _, running = campaign_jobs(client)
    path, held = campaign_jobs(client, key="resume-all-second")
    assert client.post(path + "/pause").is_success
    assert client.post(path + "/cells/2/start").is_success
    store.pause(running[0], "account_error", "401")
    store.pause(running[1], "credit_admission", "in flight")
    store.pause(held[2], "account_error", "401")
    _, skipped = resume_all(client)
    assert set(skipped) == set(held) - {held[2]}
    recovering = store.rows("SELECT job_id FROM jobs WHERE status='recovering'")
    assert {j["job_id"] for j in recovering} == {running[0], running[1], held[2]}


def test_drain_disk_and_code_mismatch_keep_games_paused(setup_client, monkeypatch):
    client, store, identity = setup_client
    job = smoke(store, "guarded")
    store.pause(job, "account_error", "401")
    def still_blocked(reason):
        # Bulk retry clears the account stop. The remaining hold must also
        # prevent a direct retry from this game's own controls.
        _, skipped = resume_all(client)
        assert store.state("account_stop") is None
        assert any(reason in detail for detail in skipped[job])
        response = client.post(f"/api/jobs/{job}/resume")
        assert response.status_code == 409 and reason in response.json()["detail"]
        assert store.job(job)["status"] == "paused"

    store.set_state("drain", True)
    still_blocked("maintenance")
    store.set_state("drain", False)
    monkeypatch.setenv("MB_DISK_RESERVE_GB", "1e12")
    still_blocked("Storage")
    monkeypatch.delenv("MB_DISK_RESERVE_GB")
    identity.write_text('{"git_sha": "newer", "image_digest": "newer-image"}')
    still_blocked("app was updated")


def test_job_shared_and_unknown_budgets_fail_closed(setup_client):
    client, store, _ = setup_client
    spent, unknown = smoke(store, "spent", cost_budget=0.05), smoke(store, "unknown", cost_budget=5.0)
    add_call(store, spent, "spent-1", 0.10)
    add_call(store, unknown, "unknown-1", None, "missing")
    _, jobs = campaign_jobs(client, cost_budget=0.05)
    add_call(store, jobs[3], "shared-1", 0.10)
    for job_id in (spent, unknown, *jobs):
        store.pause(job_id, "account_error", "402")
    _, skipped = resume_all(client)
    assert set(skipped) == {spent, unknown, *jobs}
    assert all(store.job(job_id)["status"] == "paused" for job_id in skipped)
    assert any("missing or unknown cost" in reason for reason in skipped[unknown])
    assert all("Campaign" in skipped[job][0] for job in jobs)


def test_demo_mode_resumes_test_games_only(setup_client, monkeypatch):
    client, store, _ = setup_client
    path, jobs = campaign_jobs(client)
    test_game = smoke(store, "demo-smoke")
    legacy = store.create_job(run_config(123, "legacy"), kind="single", key="legacy")["job_id"]
    store.pause(legacy, "operator")
    store.pause(test_game, "account_error", "401")
    store.pause(jobs[0], "account_error", "401")
    monkeypatch.setenv("MB_DEMO", "1")
    store.set_state("preflight", {"passed": False})
    _, skipped = resume_all(client)
    assert store.job(test_game)["status"] == "recovering"
    assert store.job(jobs[0])["status"] == "paused" and any("Demo mode" in reason for reason in skipped[jobs[0]])
    assert client.post(f"/api/jobs/{legacy}/resume").json()["status"] == "recovering"
    assert "Demo mode" in client.post(path + "/run").json()["detail"]


def test_live_writer_is_reported_as_waiting(setup_client):
    client, store, _ = setup_client
    job = smoke(store, "busy-writer")
    store.pause(job, "provider_unavailable", "503")
    with writer_lock(store.root / "runs" / store.job(job)["run_id"] / ".writer.lock"):
        body, skipped = resume_all(client)
    assert body["waiting_for_worker"] == [job] and not skipped
    assert store.job(job)["status"] == "paused"
    assert resume_all(client)[0]["waiting_for_worker"] == []
    assert store.job(job)["status"] == "recovering"
