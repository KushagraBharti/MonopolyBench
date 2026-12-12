"""Real campaign transactions and supervisor ticks, with worker processes disabled."""
from contextlib import contextmanager
import json
from pathlib import Path
import time

import pytest

from monopoly_arena.campaign_controls import (
    cancel_campaign,
    pause_campaign,
    resume_campaign_jobs,
    run_campaign,
    start_cell,
)
from monopoly_arena.cloud_campaign import create_cell_job, freeze, run_config
from monopoly_arena.job_store import CampaignClosed, JobStore
from monopoly_arena.journal import Journal
from monopoly_arena.supervisor import Supervisor
from monopoly_arena.worker import build_identity, writer_lock


@pytest.fixture
def store(tmp_path, monkeypatch):
    class Child:
        returncode = None

        def poll(self):
            return self.returncode

    # Both the worker and the finalizer must stay offline.
    monkeypatch.setattr("monopoly_arena.supervisor.subprocess.Popen", lambda command: Child())
    identity_file = tmp_path / "build.json"
    identity_file.write_text(json.dumps({"git_sha": "test", "image_digest": "test"}))
    monkeypatch.setenv("MB_BUILD_INFO", str(identity_file))
    monkeypatch.setenv("MB_DISK_RESERVE_GB", "0")
    monkeypatch.setenv("MB_MAX_ACTIVE_GAMES", "5")
    ledger = JobStore(tmp_path / "data")
    ledger.set_state("preflight", {"passed": True, "created_at": time.time(), **build_identity()})
    return ledger


def freeze_campaign(store, seeds, concurrency):
    template = Path(__file__).resolve().parents[4] / "campaigns" / "monopoly-long-v2-frontier-2026q4.json"
    config = json.loads(template.read_text())
    config.update(campaign_id="controls-test", seeds=seeds, execution_order_seed=42, concurrency=concurrency)
    freeze(store, config)
    return config["campaign_id"]


@pytest.fixture
def campaign(store):
    return freeze_campaign(store, [1], concurrency=2)


def jobs(store):
    return store.rows("SELECT * FROM jobs ORDER BY cell_index")


def test_eight_slots_are_shared_with_standalone_games_in_launch_order(store, monkeypatch):
    campaign = freeze_campaign(store, [10, 11], concurrency=8)
    run_campaign(store, campaign)
    ranked = [job["job_id"] for job in sorted(jobs(store), key=lambda job: job["execution_rank"])]
    single = store.create_job(run_config(9, "single"), kind="single", key="single", rank=-1)["job_id"]
    smoke = store.create_job(run_config(8, "smoke", max_turns=5), kind="smoke", key="smoke")["job_id"]
    supervisor = Supervisor(store)
    monkeypatch.delenv("MB_MAX_ACTIVE_GAMES")
    with writer_lock(store.root / "runs/smoke/.writer.lock"):
        supervisor.tick()
        assert store.job(smoke)["status"] == "queued"
        assert list(supervisor.children) == [single, *ranked[:4]]
    # The unblocked smoke job gets priority, even with a queue at the global limit.
    monkeypatch.setenv("MB_MAX_ACTIVE_GAMES", "99")
    supervisor.tick()
    assert list(supervisor.children) == [single, *ranked[:4], smoke, *ranked[4:6]]
    for finished in (single, smoke):
        store.execute("UPDATE jobs SET status='completed' WHERE job_id=?", (finished,))
        supervisor.children[finished].returncode = 0
    supervisor.tick()
    assert list(supervisor.children) == ranked


def test_live_children_hold_campaign_slots_through_pause_and_resume(store, campaign):
    run_campaign(store, campaign)
    supervisor = Supervisor(store)
    supervisor.tick()
    manual, running = supervisor.children
    store.pause(manual, "operator")
    pause_campaign(store, campaign)
    run_campaign(store, campaign)
    supervisor.tick()
    assert set(supervisor.children) == {manual, running}
    supervisor.children[manual].returncode = 0
    supervisor.tick()
    assert len(supervisor.children) == 2 and running in supervisor.children
    assert manual not in supervisor.children and store.job(manual)["pause_reason"] == "operator"
    assert len(store.rows("SELECT * FROM executions")) == 3


def test_boot_preflight_holds_unstarted_games_but_allows_recovery(store, campaign, monkeypatch):
    monkeypatch.setenv("MB_MAX_ACTIVE_GAMES", "2")
    run_campaign(store, campaign)
    started = jobs(store)[0]["job_id"]
    store.claim(started)
    pause_campaign(store, campaign)
    run_campaign(store, campaign)
    new = store.create_job(run_config(9, "new"), kind="single", key="new")

    # After an operator resume, even games that never started can be recovering.
    passed = store.state("preflight")
    store.set_state("preflight", {"passed": False, "status": "running"})
    supervisor = Supervisor(store)
    supervisor.tick()
    assert list(supervisor.children) == [started]
    assert store.claim(new["job_id"], scheduled=True) is None
    store.set_state("preflight", passed)
    store.set_state("account_stop", True)
    assert store.claim(new["job_id"], scheduled=True) is None
    assert len(store.rows("SELECT * FROM executions")) == 2
    store.set_state("account_stop", False)
    supervisor.tick()
    assert len(supervisor.children) == 2


def test_pause_closes_individual_admission_at_the_first_commit(store, campaign, monkeypatch):
    start_cell(store, campaign, 0)
    start_cell(store, campaign, 1)
    selected = jobs(store)[0]["job_id"]
    store.pause(selected, "operator")
    start_cell(store, campaign, 0)
    supervisor = Supervisor(store)
    connect = store.connect
    observed = False

    @contextmanager
    def tick_after_commit():
        nonlocal observed
        with connect() as db:
            yield db
            wrote = db.total_changes
        if wrote and not observed:
            observed = True
            supervisor.tick()

    monkeypatch.setattr(store, "connect", tick_after_commit)
    pause_campaign(store, campaign)
    assert observed and not supervisor.children
    assert store.claim(selected) is None  # A supervisor may have selected this game before Pause.
    assert not store.rows("SELECT * FROM executions")
    assert all(job["pause_reason"] == "campaign_operator" for job in jobs(store))
    assert store.rows("SELECT reason FROM pauses") == [{"reason": "campaign_operator"}] * 2


def test_campaign_pause_wins_over_a_stale_supervisor_read(store, campaign, monkeypatch):
    run_campaign(store, campaign)

    def pause_before_resume(current_store, campaign_id):
        pause_campaign(current_store, campaign_id)
        resume_campaign_jobs(current_store, campaign_id)

    monkeypatch.setattr("monopoly_arena.supervisor.resume_campaign_jobs", pause_before_resume)
    supervisor = Supervisor(store)
    supervisor.tick()
    assert not supervisor.children
    assert {job["status"] for job in jobs(store)} == {"paused"}
    assert {job["pause_reason"] for job in jobs(store)} == {"campaign_operator"}


def test_busy_writer_defers_resume_and_other_holds_survive(store, campaign):
    run_campaign(store, campaign)
    active, manual, outage, budget = jobs(store)
    job_id = active["job_id"]
    old = Journal(store, job_id, store.claim(job_id))
    store.pause(manual["job_id"], "operator")
    store.pause(outage["job_id"], "provider_unavailable")
    store.pause(budget["job_id"], "budget")
    holds = store.rows("SELECT * FROM pauses ORDER BY job_id")
    pause_campaign(store, campaign)
    supervisor = Supervisor(store)
    with writer_lock(store.root / "runs" / active["run_id"] / ".writer.lock"):
        run_campaign(store, campaign)
        supervisor.tick()
        assert not supervisor.children and store.job(job_id)["pause_reason"] == "campaign_operator"
        old.fenced()
    supervisor.tick()
    assert list(supervisor.children) == [job_id]
    assert store.rows("SELECT * FROM pauses ORDER BY job_id") == holds
    assert store.state("resume_epoch:" + job_id) == 1
    with pytest.raises(RuntimeError, match="Stale writer fencing token"):
        old.fenced()


def test_only_individually_started_game_can_retry_an_outage_while_paused(store, campaign):
    start_cell(store, campaign, 0)
    held, = jobs(store)
    store.pause(held["job_id"], "provider_unavailable")
    pause_campaign(store, campaign)
    start_cell(store, campaign, 1)
    start_cell(store, campaign, 1)
    _, individual = jobs(store)
    store.pause(individual["job_id"], "provider_unavailable")
    supervisor = Supervisor(store)
    supervisor.tick()
    assert not supervisor.children
    store.execute("UPDATE pauses SET next_retry_at=0")
    supervisor.tick()
    assert list(supervisor.children) == [individual["job_id"]]
    assert store.job(held["job_id"])["status"] == "paused"
    assert len(jobs(store)) == 2


def test_cancel_stops_open_games_and_keeps_the_failed_original(store):
    campaign = freeze_campaign(store, [1, 2], concurrency=2)
    for cell in range(5):
        start_cell(store, campaign, cell)
    queued, running, recovering, paused, failed = jobs(store)
    store.claim(running["job_id"])
    store.pause(recovering["job_id"], "operator")
    store.resume(recovering["job_id"])
    store.pause(paused["job_id"], "operator")
    store.execute("UPDATE jobs SET status='failed' WHERE job_id=?", (failed["job_id"],))
    selected, = store.rows("SELECT * FROM cells WHERE cell_index=5")
    cancel_campaign(store, campaign)
    with pytest.raises(CampaignClosed):
        create_cell_job(store, selected)
    supervisor = Supervisor(store)
    supervisor.tick()
    assert not supervisor.children
    assert len(jobs(store)) == 5 and store.job(failed["job_id"])["status"] == "failed"
    assert all(job["ended_at"] is not None for job in jobs(store) if job["status"] == "cancelled")
    assert not store.rows("SELECT * FROM account_state WHERE key LIKE 'individual_start:%'")
    assert store.rows("SELECT COUNT(*) AS n FROM cells WHERE status='cancelled'") == [{"n": 7}]
    # A repeat submission can retrieve the cancelled record, never schedule a replacement.
    repeated = store.create_job(json.loads(queued["config_json"]), kind="campaign",
                                key=queued["idempotency_key"], campaign_id=campaign)
    assert repeated["job_id"] == queued["job_id"] and repeated["status"] == "cancelled"


def test_individual_technical_rerun_reuses_seed_seats_and_rank_only_once(store, campaign, monkeypatch):
    connect = store.connect

    @contextmanager
    def inspect_publication():
        with connect() as db:
            yield db
            changed = db.total_changes
        if changed:
            # A concurrent dashboard must never see a chargeable game
            # without a cell, even if the process exits at this commit.
            with connect() as reader:
                assert not reader.execute("""SELECT 1 FROM jobs LEFT JOIN cells USING(job_id)
                    WHERE jobs.status='queued' AND cells.job_id IS NULL""").fetchone()

    monkeypatch.setattr(store, "connect", inspect_publication)
    start_cell(store, campaign, 0)
    original, = jobs(store)
    store.execute("UPDATE jobs SET status='failed'")
    supervisor = Supervisor(store)
    supervisor.tick()
    rerun, = store.rows("SELECT * FROM jobs WHERE rerun_of_job_id=?", (original["job_id"],))
    assert list(supervisor.children) == [rerun["job_id"]]
    config = json.loads(original["config_json"])
    assert json.loads(rerun["config_json"]) == {**config, "run_id": original["run_id"] + "-rerun1"}
    assert (rerun["seed"], rerun["execution_rank"]) == (original["seed"], original["execution_rank"])
    assert store.job(original["job_id"]) == original | {"status": "failed"}
    cell, = store.rows("SELECT job_id,rerun_count FROM cells WHERE cell_index=0")
    assert cell == {"job_id": rerun["job_id"], "rerun_count": 1}
    store.execute("UPDATE jobs SET status='failed' WHERE job_id=?", (rerun["job_id"],))
    supervisor.children[rerun["job_id"]].returncode = 1
    supervisor.tick()
    assert not supervisor.children and len(jobs(store)) == 2


def test_paused_campaign_waits_for_finalization_and_any_technical_rerun(store, campaign):
    run_campaign(store, campaign)
    store.execute("UPDATE jobs SET status='completed',export_status='ready' WHERE cell_index!=0")
    store.execute("UPDATE jobs SET status='finalizing' WHERE cell_index=0")
    pause_campaign(store, campaign)
    supervisor = Supervisor(store)
    supervisor.tick()
    assert store.rows("SELECT status FROM campaigns") == [{"status": "paused"}]
    with pytest.raises(ValueError, match="finished"):
        start_cell(store, campaign, 1)

    store.execute("UPDATE jobs SET status='failed' WHERE cell_index=0")
    supervisor.tick()
    assert store.rows("SELECT status FROM campaigns") == [{"status": "paused"}]
    rerun, = store.rows("SELECT * FROM jobs WHERE rerun_of_job_id IS NOT NULL")
    assert rerun["cell_index"] == 0 and not supervisor.children
    start_cell(store, campaign, 0)
    supervisor.tick()
    assert list(supervisor.children) == [rerun["job_id"]]
    store.execute("UPDATE jobs SET status='completed' WHERE job_id=?", (rerun["job_id"],))
    supervisor.children[rerun["job_id"]].returncode = 0
    supervisor.tick()
    assert store.rows("SELECT status FROM campaigns") == [{"status": "done"}]


def test_cancel_during_build_check_cannot_reopen_campaign(store, campaign, monkeypatch):
    def cancel_after_read():
        cancel_campaign(store, campaign)
        return build_identity()

    monkeypatch.setattr("monopoly_arena.worker.build_identity", cancel_after_read)
    with pytest.raises(ValueError, match="cancelled"):
        run_campaign(store, campaign)
    assert store.rows("SELECT status FROM campaigns") == [{"status": "cancelled"}]
    assert not jobs(store)


def test_cancel_during_individual_admission_cannot_restore_an_override(store, campaign, monkeypatch):
    from monopoly_arena.budget import budget_status

    def cancel_after_check(current_store, job_id):
        status = budget_status(current_store, job_id)
        cancel_campaign(current_store, campaign)
        return status

    monkeypatch.setattr("monopoly_arena.budget.budget_status", cancel_after_check)
    with pytest.raises(ValueError):
        start_cell(store, campaign, 0)
    job, = jobs(store)
    assert job["status"] == "cancelled" and not store.state("individual_start:" + job["job_id"])
