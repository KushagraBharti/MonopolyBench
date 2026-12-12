"""Run concurrent game processes against loopback fixtures, optionally killing one.

Results live in a temporary directory printed at completion. No production keys
or host URLs are inherited by the child processes.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

from monopoly_arena.cloud_campaign import run_config
from monopoly_arena.job_store import JobStore
from monopoly_telemetry.export import unpack_verified
from monopoly_telemetry.writer_jsonl import atomic_write


def stop(process: subprocess.Popen) -> bool:
    if process.poll() is not None:
        return False
    process.kill()
    return process.wait() == -signal.SIGKILL


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--games", type=int, default=5)
    parser.add_argument("--turns", type=int, default=5, help="0 means uncapped")
    parser.add_argument("--interrupt", action="store_true")
    parser.add_argument("--timeout", type=int, default=3600, help="total time limit in seconds")
    args = parser.parse_args()
    if args.games < 1 or args.turns < 0 or args.timeout < 1:
        parser.error("--games and --timeout must be positive and --turns must be nonnegative")
    root = Path(tempfile.mkdtemp(prefix="monopoly-cloud-soak-")).resolve()
    print(f"Soak evidence at {root}", file=sys.stderr)
    deadline = time.monotonic() + args.timeout

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError(f"Soak timed out. See {root}")
        return left

    repo = Path(__file__).resolve().parents[1]
    build = root / "build.json"
    build.write_text(json.dumps({"git_sha": "mock-soak", "image_digest": "mock-soak"}))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {key: os.environ[key] for key in ("PATH", "PYTHONPATH", "HOME", "TMPDIR", "LANG", "LC_ALL") if key in os.environ}
    env.update(MB_TEST_MODE="1", MB_OPENROUTER_BASE_URL=f"http://127.0.0.1:{port}/api/v1",
               MB_MOCK_PORT=str(port), OPENROUTER_API_KEY="mock-only", MB_DATA_DIR=str(root / "data"),
               MB_DISK_RESERVE_GB="0", MB_BUILD_INFO=str(build))
    scenarios = root / "scenarios.json"
    if args.interrupt:
        # Keep just the first request pending, even on a one-turn game.
        scenarios.write_text(json.dumps({"soak-0-dec-000000:0:0": "trickle"}))
        env["MB_MOCK_SCENARIOS"] = str(scenarios)
    store = JobStore(root / "data")
    # Freeze the same mock build and provider mode in the parent and children.
    with patch.dict(os.environ, env, clear=True), (root / "mock.log").open("w") as log, ExitStack() as cleanup:
        mock = subprocess.Popen([sys.executable, str(repo / "scripts/mock_openrouter_server.py")], stdout=log, stderr=log)
        cleanup.callback(stop, mock)
        local = build_opener(ProxyHandler({}))
        for _ in range(100):
            if mock.poll() is not None:
                raise RuntimeError(f"Mock server exited. See {root / 'mock.log'}")
            timeout = min(1, remaining())
            try:
                with local.open(env["MB_OPENROUTER_BASE_URL"] + "/models", timeout=timeout) as response:
                    if json.load(response).get("data"):
                        break
            except OSError:
                pass
            time.sleep(0.1)
        else:
            raise TimeoutError(f"Mock server did not become ready. See {root / 'mock.log'}")

        def launch(job_id: str, index: int) -> subprocess.Popen:
            execution = store.claim(job_id)
            if not execution:
                raise RuntimeError(f"Could not claim {job_id}")
            with (root / f"worker-{index}.log").open("a") as output:
                worker = subprocess.Popen([sys.executable, "-m", "monopoly_arena.worker", "--job", job_id,
                                           "--execution", execution], stdout=output, stderr=output)
            cleanup.callback(stop, worker)
            return worker

        jobs, children = [], []
        for i in range(args.games):
            remaining()
            config = run_config(100 + i, f"soak-{i}", max_turns=args.turns or None)
            job = store.create_job(config, kind="smoke", key=f"soak-{i}")
            jobs.append(job)
            children.append(launch(job["job_id"], i))
        interrupted = False
        first = jobs[0]["job_id"]
        while any(p.poll() is None for p in children):
            remaining()
            if mock.poll() is not None:
                raise RuntimeError(f"Mock server exited. See {root / 'mock.log'}")
            if args.interrupt and not interrupted:
                state, = store.rows("""SELECT status, EXISTS(
                    SELECT 1 FROM calls WHERE job_id=jobs.job_id AND state='intent'
                ) AS pending FROM jobs WHERE job_id=?""", (first,))
                if children[0].poll() is not None or state["status"] != "running":
                    raise RuntimeError("First worker finished before interruption")
                if state["pending"]:
                    if not stop(children[0]):
                        raise RuntimeError("First worker exited before it could be interrupted")
                    atomic_write(scenarios, b"{}")
                    store.execute("UPDATE jobs SET status='recovering' WHERE job_id=? AND status='running'", (first,))
                    children[0] = launch(first, 0)
                    interrupted = True
            time.sleep(0.1)
        if any(child.poll() != 0 for child in children):
            raise RuntimeError(f"A worker exited unsuccessfully. See {root}")
        if args.interrupt and (not interrupted or not store.job(first)["recovered"]):
            raise RuntimeError("Requested interruption and recovery were not verified")
        for job in jobs:
            job_id = job["job_id"]
            current = store.job(job_id)
            if current["status"] != "finalizing":
                raise AssertionError(current)
            subprocess.run([sys.executable, "-m", "monopoly_arena.finalizer", "--job", job_id],
                           check=True, stdout=log, stderr=log, timeout=min(300, remaining()))
            current = store.job(job_id)
            if current["status"] != "completed" or current["replay_status"] != "passed":
                raise AssertionError(current)
            package, = store.rows("SELECT path, manifest_sha256 FROM exports WHERE scope='job' AND scope_id=?", (job_id,))
            inventory = unpack_verified(Path(package["path"]), root / "verified" / job["run_id"])
            if inventory["tree_sha256"] != package["manifest_sha256"]:
                raise ValueError(f"Verified package differs from the export ledger for {job_id}")
            remaining()
    print(json.dumps({"games": args.games, "turns": args.turns or None, "interrupted": interrupted, "verified": True, "evidence": str(root)}))


if __name__ == "__main__":
    main()
