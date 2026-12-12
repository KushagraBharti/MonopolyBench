"""Operator controls preserve worker locks and individually paused games."""
from __future__ import annotations

import json
import sqlite3
import time

from .cloud_campaign import enqueue_cells, create_cell_job
from .job_store import JobStore, encode


def _check_build(store: JobStore, campaign_id: str) -> None:
    from .worker import build_identity
    rows = store.rows("SELECT git_sha,image_digest,status FROM campaigns WHERE campaign_id=?", (campaign_id,))
    if not rows:
        raise KeyError(campaign_id)
    campaign = rows[0]
    if campaign["status"] not in {"frozen", "paused", "running"}:
        raise ValueError("This campaign has finished or was cancelled.")
    identity = build_identity()
    if any(campaign[key] != identity[key] for key in ("git_sha", "image_digest")):
        raise ValueError("The app version changed. Create a new campaign before starting games.")


def _transition(db: sqlite3.Connection, campaign_id: str, status: str) -> None:
    changed = db.execute("""UPDATE campaigns SET status=?
        WHERE campaign_id=? AND status IN ('frozen','running','paused')""", (status, campaign_id)).rowcount
    if not changed:
        if not db.execute("SELECT 1 FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone():
            raise KeyError(campaign_id)
        raise ValueError("This campaign has finished or was cancelled.")


def pause_campaign(store: JobStore, campaign_id: str) -> None:
    # No observer can see a paused campaign with live individual overrides.
    # In-flight calls can finish at the next worker boundary.
    with store.connect() as db:
        _transition(db, campaign_id, "paused")
        now = time.time()
        db.execute("""UPDATE account_state SET value_json='false',updated_at=?
            WHERE key IN (SELECT 'individual_start:' || job_id FROM jobs WHERE campaign_id=?)""",
            (now, campaign_id))
        db.execute("""INSERT OR REPLACE INTO pauses
            SELECT jobs.job_id, 'campaign_operator', COALESCE(retries_used + 1, 0), NULL, ?, ?
            FROM jobs LEFT JOIN pauses USING(job_id)
            WHERE campaign_id=? AND status IN ('queued','running','recovering')""",
            (now, encode({"detail": ""}), campaign_id))
        db.execute("""UPDATE jobs SET status='paused',pause_reason='campaign_operator'
            WHERE campaign_id=? AND status IN ('queued','running','recovering')""", (campaign_id,))
    store.audit("campaign_pause", {"campaign_id": campaign_id}, "dashboard")


def run_campaign(store: JobStore, campaign_id: str) -> None:
    _check_build(store, campaign_id)
    with store.connect() as db:
        _transition(db, campaign_id, "running")
    # Materialize all games now so every board link is available in the response.
    enqueue_cells(store)
    resume_campaign_jobs(store, campaign_id)
    store.audit("campaign_run", {"campaign_id": campaign_id}, "dashboard")


def resume_campaign_jobs(store: JobStore, campaign_id: str) -> None:
    from .worker import writer_lock
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        pending = db.execute("""SELECT job_id,run_id FROM jobs JOIN campaigns USING(campaign_id)
            WHERE campaign_id=? AND campaigns.status='running'
              AND jobs.status='paused' AND pause_reason='campaign_operator'""", (campaign_id,)).fetchall()
        for job in pending:
            try:
                with writer_lock(store.root / "runs" / job["run_id"] / ".writer.lock"):
                    store.resume_locked(db, job["job_id"])
            except BlockingIOError:
                # Never wait inside a transaction. The supervisor retries on its next tick.
                continue


def start_cell(store: JobStore, campaign_id: str, cell_index: int) -> None:
    _check_build(store, campaign_id)
    rows = store.rows("SELECT * FROM cells WHERE campaign_id=? AND cell_index=?", (campaign_id, cell_index))
    if not rows:
        raise KeyError(cell_index)
    cell = rows[0]
    if cell["status"] == "cancelled":
        raise ValueError("This game was cancelled and cannot be started.")
    job = store.job(cell["job_id"]) if cell["job_id"] else create_cell_job(store, cell)
    from .budget import budget_status
    budget = budget_status(store, job["job_id"])
    if budget["blocked"]:
        raise ValueError(budget["detail"])
    if job["status"] == "paused":
        store.resume(job["job_id"], individual=True, expected_reason=job["pause_reason"])
    else:
        with store.connect() as db:
            store.allow_individual_start(db, job["job_id"])
    store.audit("campaign_cell_start", {"campaign_id": campaign_id, "cell_index": cell_index, "job_id": job["job_id"]}, "dashboard")


def cancel_campaign(store: JobStore, campaign_id: str) -> None:
    with store.connect() as db:
        _transition(db, campaign_id, "cancelled")
        db.execute("UPDATE jobs SET status='cancelled',ended_at=? WHERE campaign_id=? AND status IN ('queued','running','recovering','paused')", (time.time(), campaign_id))
        db.execute("UPDATE cells SET status='cancelled' WHERE campaign_id=? AND job_id IS NULL", (campaign_id,))
        db.execute("""DELETE FROM account_state
            WHERE key IN (SELECT 'individual_start:' || job_id FROM jobs WHERE campaign_id=?)""", (campaign_id,))
    store.audit("campaign_cancel", {"campaign_id": campaign_id}, "dashboard")


def pause_shared_budget(store: JobStore, job_id: str) -> None:
    """One exhausted shared threshold holds every game, including queued jobs."""
    job = store.job(job_id)
    if not job["campaign_id"]:
        return
    rows = store.rows("SELECT config_json,status FROM campaigns WHERE campaign_id=?", (job["campaign_id"],))
    if rows and rows[0]["status"] in {"frozen", "running", "paused"} and json.loads(rows[0]["config_json"]).get("cost_budget") is not None:
        pause_campaign(store, job["campaign_id"])
