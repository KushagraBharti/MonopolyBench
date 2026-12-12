from __future__ import annotations

import asyncio
from collections import Counter
import json
import os
import signal
import subprocess
import sys
import time
from typing import Callable

from .cloud_campaign import enqueue_cells
from .campaign_controls import resume_campaign_jobs
from .cloud_preflight import preflight
from .execution_policy import data_root, worker_limits
from .job_store import JobStore, CampaignClosed, boot_ready, control_pause
from .worker import writer_lock


class Supervisor:
    def __init__(self, store: JobStore):
        self.store = store
        self.children: dict[str, subprocess.Popen] = {}
        self.finalizer: subprocess.Popen | None = None

    def _reconcile(self) -> list[str] | None:
        """Finish work even during a drain. Release DB locks before starting child processes."""
        store = self.store
        self.children = {key: child for key, child in self.children.items() if child.poll() is None}
        finalize = self.finalizer is None or self.finalizer.poll() is not None
        with store.connect() as db:
            db.execute("""UPDATE cells SET status=(SELECT status FROM jobs WHERE jobs.job_id=cells.job_id)
                WHERE rowid IN (SELECT cells.rowid FROM cells JOIN jobs USING(job_id)
                                WHERE cells.status IS NOT jobs.status)""")
            db.execute("""UPDATE campaigns SET status='done' WHERE status IN ('running','paused','frozen')
                AND EXISTS(SELECT 1 FROM cells WHERE cells.campaign_id=campaigns.campaign_id)
                AND NOT EXISTS(SELECT 1 FROM cells WHERE cells.campaign_id=campaigns.campaign_id
                    AND (cells.status NOT IN ('completed','failed','cancelled')
                         OR (cells.status='failed' AND cells.rerun_count=0)))""")
            running = db.execute("SELECT job_id,run_id FROM jobs WHERE status='running'").fetchall()
            candidates = db.execute("""SELECT job_id,run_id,value_json FROM jobs
                LEFT JOIN account_state ON key='finalize_retry:' || job_id
                WHERE status IN ('finalizing','failed','cancelled') AND export_status IS NULL
                ORDER BY created_at""").fetchall() if finalize else []
            reruns = db.execute("""SELECT jobs.job_id, jobs.config_json, jobs.campaign_id,
                    jobs.cell_index, jobs.execution_rank FROM jobs JOIN campaigns USING(campaign_id)
                JOIN cells USING(job_id) WHERE jobs.status='failed' AND jobs.kind='campaign'
                AND campaigns.status NOT IN ('cancelled','done') AND cells.rerun_count=0""").fetchall()
            campaigns = None if control_pause(db) else [
                row[0] for row in db.execute("SELECT campaign_id FROM campaigns WHERE status='running'")
            ]

        for job in running:
            if job["job_id"] in self.children:
                continue
            try:
                with writer_lock(store.root / "runs" / job["run_id"] / ".writer.lock"):
                    store.execute("UPDATE jobs SET status='recovering' WHERE job_id=? AND status='running'", (job["job_id"],))
            except BlockingIOError:
                continue
        for job in candidates:
            if job["job_id"] in self.children or (job["value_json"] and json.loads(job["value_json"]) > time.time()):
                continue
            try:
                with writer_lock(store.root / "runs" / job["run_id"] / ".writer.lock"):
                    pass
            except BlockingIOError:
                continue
            self.finalizer = subprocess.Popen([sys.executable, "-m", "monopoly_arena.finalizer", "--job", job["job_id"]])
            break
        for job in reruns:
            config = json.loads(job["config_json"])
            config["run_id"] += "-rerun1"
            try:
                store.create_job(config, kind="campaign", key="rerun:" + job["job_id"],
                                 campaign_id=job["campaign_id"], cell_index=job["cell_index"],
                                 rank=job["execution_rank"], rerun_of=job["job_id"])
            except CampaignClosed:
                continue
        return campaigns

    def tick(self) -> None:
        store = self.store
        campaigns = self._reconcile()
        limits = worker_limits()
        if campaigns is None or not limits.has_space(store.root):
            return
        for campaign_id in campaigns:
            resume_campaign_jobs(store, campaign_id)

        with store.admission() as batch:
            db = batch.db
            if control_pause(db):
                return
            db.execute("""UPDATE jobs SET status='recovering',pause_reason=NULL WHERE status='paused'
                AND job_id IN (SELECT job_id FROM pauses WHERE next_retry_at<=?)
                AND (campaign_id IS NULL OR campaign_id IN (SELECT campaign_id FROM campaigns WHERE status='running')
                     OR EXISTS(SELECT 1 FROM account_state WHERE key='individual_start:'||jobs.job_id AND value_json='true'))""",
                (time.time(),))
            enqueue_cells(batch)
            ready = db.execute("""SELECT job_id,run_id,campaign_id,jobs.status,started_at
                FROM jobs LEFT JOIN campaigns USING(campaign_id)
                WHERE jobs.status IN ('recovering','queued') AND (jobs.kind IN ('smoke','single') OR campaigns.status='running'
                    OR EXISTS(SELECT 1 FROM account_state WHERE key='individual_start:'||jobs.job_id AND value_json='true'))
                ORDER BY jobs.status='recovering' DESC,jobs.kind='smoke' DESC,execution_rank,jobs.created_at""").fetchall()
            if not ready:
                return

            # A paused job still occupies its slot until its child actually exits.
            live: dict[str, str | None] = dict.fromkeys(self.children)
            live.update(db.execute("SELECT job_id,campaign_id FROM jobs WHERE status='running'"))
            active = len(live)
            if active >= limits.active_games:
                return
            if self.children:
                marks = ",".join("?" for _ in self.children)
                live.update(db.execute(f"SELECT job_id,campaign_id FROM jobs WHERE job_id IN ({marks})", tuple(self.children)))
            campaign_active = Counter(key for key in live.values() if key)
            campaign_limits = {
                row[0]: int(json.loads(row[1]).get("concurrency") or 1)
                for row in db.execute("""SELECT campaign_id,config_json FROM campaigns WHERE campaign_id IN
                    (SELECT campaign_id FROM jobs WHERE status IN ('recovering','queued'))""")
            }
            checked = boot_ready(db)

        for job in ready:
            if job["job_id"] in self.children:
                continue
            if active >= limits.active_games:
                break
            campaign_id = job["campaign_id"]
            if campaign_id and campaign_active[campaign_id] >= campaign_limits.get(campaign_id, 1):
                continue
            # Resuming a paused queue entry also sets recovering. Only a game
            # with an actual prior execution can proceed during boot preflight.
            if not checked and (job["status"] == "queued" or job["started_at"] is None):
                continue
            try:
                with writer_lock(store.root / "runs" / job["run_id"] / ".writer.lock"):
                    pass
            except BlockingIOError:
                continue
            execution = store.claim(job["job_id"], scheduled=True)
            if execution:
                self.children[job["job_id"]] = subprocess.Popen([sys.executable, "-m", "monopoly_arena.worker", "--job", job["job_id"], "--execution", execution])
                store.audit("launch", {"job_id": job["job_id"], "execution_id": execution})
                active += 1
                if campaign_id:
                    campaign_active[campaign_id] += 1


async def run_supervisor(store: JobStore, stopping: Callable[[], bool]) -> None:
    # Preflight can take minutes. Keep recovery and the drain signal responsive
    # while new jobs remain gated on a fresh successful report.
    store.set_state("preflight", {"passed": False, "status": "running"})
    check = asyncio.create_task(preflight(store))
    supervisor = Supervisor(store)
    try:
        while not stopping():
            supervisor.tick()
            await asyncio.sleep(2)
    finally:
        check.cancel()
        await asyncio.gather(check, return_exceptions=True)
        deadline = time.monotonic() + max(0, int(os.getenv("RAILWAY_DEPLOYMENT_DRAINING_SECONDS", "180")) - 10)
        processes = list(supervisor.children.values())
        if supervisor.finalizer:
            processes.append(supervisor.finalizer)
        while any(p.poll() is None for p in processes) and time.monotonic() < deadline:
            await asyncio.sleep(0.5)
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait()


def main() -> None:
    store = JobStore(data_root())
    with writer_lock(store.root / ".supervisor.lock"):
        store.set_state("drain", False)
        store.execute("UPDATE jobs SET status='recovering',pause_reason=NULL WHERE status='paused' AND pause_reason='drain'")
        stopping = False

        def stop(*_: object) -> None:
            nonlocal stopping
            stopping = True
            store.set_state("drain", True)

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        asyncio.run(run_supervisor(store, lambda: stopping))


if __name__ == "__main__":
    main()
