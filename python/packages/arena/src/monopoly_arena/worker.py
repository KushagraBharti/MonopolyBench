from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import time
from typing import Iterator, Any

from monopoly_telemetry.writer_jsonl import atomic_write, read_jsonl_strict
from .cloud_client import CloudClient
from .execution_policy import OperationalPause, VERSION, data_root, matches_provider_mode, storage_full
from .job_store import JobStore, encode
from .journal import Journal, JournalRunFiles
from .llm_runner import LlmRunner
from .player_config import build_single_player_config


@contextmanager
def writer_lock(path: Path) -> Iterator[None]:
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def build_identity() -> dict[str, Any]:
    path = Path(os.getenv("MB_BUILD_INFO", "build_info.json"))
    if path.exists():
        identity = json.loads(path.read_text())
        if os.getenv("MB_IMAGE_DIGEST"):
            identity["image_digest"] = os.environ["MB_IMAGE_DIGEST"]
        return identity
    import subprocess
    return {"git_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
            "image_digest": os.getenv("MB_IMAGE_DIGEST", "development")}


def make_runner(store: JobStore, job: dict, client: CloudClient, files: Any, *, recover: bool) -> LlmRunner:
    config = json.loads(job["config_json"])
    players = [build_single_player_config(**p) for p in config["players"]]
    return LlmRunner(seed=config["seed"], players=players, run_id=job["run_id"], openrouter=client,
                     run_files=files, max_turns=config["max_turns"], event_delay_s=0,
                     max_trade_exchanges=20, max_auction_actions=200,
                     resume_actions=read_jsonl_strict(files.actions_path) if recover else None,
                     resume_events=read_jsonl_strict(files.events_path) if recover else None)


async def play(store: JobStore, job_id: str, execution_id: str) -> None:
    job = store.job(job_id)
    import hashlib
    if hashlib.sha256(job["config_json"].encode()).hexdigest() != job["config_sha256"]:
        raise ValueError("Frozen job configuration hash mismatch")
    config = json.loads(job["config_json"])
    if config.get("execution_policy_version") != VERSION:
        raise ValueError("Frozen job execution policy differs from current runner")
    if "provider_mode" in config and not matches_provider_mode(config["provider_mode"]):
        raise OperationalPause("provider_mode", "Worker provider mode differs from the reviewed game")
    frozen_path = store.root / "jobs" / job_id / "job.json"
    if not frozen_path.exists():
        atomic_write(frozen_path, encode(job).encode())
    elif json.loads(frozen_path.read_text())["config_sha256"] != job["config_sha256"]:
        raise ValueError("Frozen job file contradicts ledger")
    identity = build_identity()
    if any(job[key] != identity.get(key) for key in ("git_sha", "image_digest")):
        raise ValueError("Recovery code identity differs from frozen job")
    journal = Journal(store, job_id, execution_id)
    journal.recover()
    files = JournalRunFiles.create(journal, job["run_id"])
    client = CloudClient(store, job_id)
    recover = files.run_config_path.exists()
    if recover:
        store.execute("UPDATE jobs SET recovered=1 WHERE job_id=?", (job_id,))
    else:
        pricing = await client.get_models()
        from dataclasses import asdict
        atomic_write(journal.directory / "pricing_start.json", encode(asdict(pricing)).encode())
        endpoints = {}
        from .response_policy import REFUSAL_FALLBACKS, policy_manifest
        for player in config["players"]:
            model = player["openrouter_model_id"]
            endpoints[model] = asdict(await client._get_json(path=f"/models/{model}/endpoints", auth_required=False))
            fallback = REFUSAL_FALLBACKS.get(model)
            if fallback:
                endpoints[fallback] = asdict(await client._get_json(path=f"/models/{fallback}/endpoints", auth_required=False))
        import platform
        from .player_config import DEFAULT_SYSTEM_PROMPT
        source_hashes = {name: hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest() for name in ("prompting.py", "decision_resolver.py", "player_config.py", "execution_policy.py", "response_policy.py")}
        atomic_write(journal.directory / "execution_manifest.json", encode({**identity, "execution_policy_version": VERSION, "response_policy": policy_manifest(), "python": platform.python_version(), "endpoints": endpoints, "source_sha256": source_hashes, "prompt_sha256": hashlib.sha256(DEFAULT_SYSTEM_PROMPT.encode()).hexdigest(), "kind": job["kind"]}).encode())
    if recover:
        runner = make_runner(store, job, client, files, recover=True)
    else:
        with journal.transition("initialize"):
            runner = make_runner(store, job, client, files, recover=False)

    async def heartbeat() -> None:
        while True:
            store.execute("UPDATE executions SET heartbeat_at=?,pid=? WHERE execution_id=?", (time.time(), os.getpid(), execution_id))
            await asyncio.sleep(10)

    async def log_start(entry: dict[str, Any]) -> None:
        files.write_decision(entry)

    def record_step(events: list[dict[str, Any]], snapshot: dict[str, Any] | None) -> None:
        if snapshot is None:
            raise ValueError("Engine transition has no checkpoint")
        for event in events:
            files.write_event(event)
            runner._prompt_memory.update(event)
        if any(event["type"] in {"LLM_DECISION_REQUESTED", "TURN_ENDED", "GAME_ENDED"} for event in events):
            files.write_snapshot(snapshot)

    heart = asyncio.create_task(heartbeat())
    settling = runner._recovered_pending_decision_id is not None
    try:
        while not runner._engine.is_game_over():
            client.boundary(settling=settling)
            settling = False
            _, events, decision, snapshot = runner._engine.advance_until_decision(max_steps=1)
            if events:
                with journal.transition("advance", snapshot=snapshot):
                    record_step(events, snapshot)
            if decision is None:
                continue
            client.begin_decision(decision["decision_id"])
            outcome = await runner._resolve_decision(decision, log_start)
            _, events, _, snapshot = runner._engine.apply_action(outcome.action, decision_meta=outcome.decision_meta)
            with journal.transition("action", decision["decision_id"], snapshot):
                files.write_action(runner.action_entry(decision, outcome))
                files.write_decision(runner.resolved_entry(decision, outcome, events))
                record_step(events, snapshot)
            store.execute("DELETE FROM pauses WHERE job_id=?", (job_id,))
        store.execute("UPDATE jobs SET status='finalizing',outcome_json=? WHERE job_id=? AND status='running'", (encode(runner._engine.build_summary()), job_id))
    finally:
        heart.cancel()
        await client.aclose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", required=True)
    parser.add_argument("--execution", required=True)
    args = parser.parse_args()
    store = JobStore(data_root())
    job = store.job(args.job)
    signal.signal(signal.SIGTERM, store.request_drain)
    try:
        with writer_lock(store.root / "runs" / job["run_id"] / ".writer.lock"):
            try:
                asyncio.run(play(store, args.job, args.execution))
            except OperationalPause as exc:
                store.pause(args.job, exc.reason, str(exc))
                if exc.reason in {"budget", "budget_unknown"}:
                    from .campaign_controls import pause_shared_budget
                    pause_shared_budget(store, args.job)
            except Exception as exc:
                if storage_full(exc):
                    store.pause(args.job, "storage", str(exc))
                else:
                    store.execute("UPDATE jobs SET status='failed',pause_reason=?,ended_at=? WHERE job_id=? AND status NOT IN ('cancelled','completed')", (f"{type(exc).__name__}: {exc}", time.time(), args.job))
                store.audit("worker_failed", {"job_id": args.job, "error": str(exc)})
            finally:
                store.execute("UPDATE executions SET ended_at=?,exit_status=? WHERE execution_id=?", (time.time(), store.job(args.job)["status"], args.execution))
    except BlockingIOError:
        return


if __name__ == "__main__":
    main()
