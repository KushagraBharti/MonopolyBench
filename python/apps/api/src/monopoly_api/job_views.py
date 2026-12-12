"""Read current jobs and their latest committed boards in one ledger snapshot."""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from monopoly_arena.budget import read_job_spending
from monopoly_arena.job_store import JobStore
from monopoly_engine import Engine
from monopoly_telemetry.writer_jsonl import decode_json


def committed_snapshot(store: JobStore, run_id: str, path: str, digest: str | None) -> dict[str, Any] | None:
    """Only present the board published for this run. A damaged board is unavailable."""
    try:
        raw = (store.root / path).read_bytes()
        if digest and hashlib.sha256(raw).hexdigest() != digest:
            return None
        board = decode_json(raw)
    except (OSError, ValueError, RecursionError):
        return None
    return board if isinstance(board, dict) and board.get("run_id") == run_id else None


def allowed_actions(status: str) -> list[str]:
    if status in {"queued", "running", "recovering"}:
        return ["pause", "cancel"]
    if status == "paused":
        return ["resume", "cancel"]
    if status in {"completed", "failed", "cancelled"}:
        return ["archive"]
    return []


def _preview(config: dict[str, Any]) -> dict[str, Any]:
    # Engine-owned initial board, never a committed checkpoint.
    return Engine(
        seed=config["seed"], run_id=config["run_id"],
        players=[{"player_id": p["player_id"], "name": p["name"]} for p in config["players"]],
        max_turns=config["max_turns"], max_trade_exchanges=config.get("max_trade_exchanges", 20),
        max_auction_actions=config.get("max_auction_actions", 200),
    ).get_snapshot()


def job_card(job: dict[str, Any]) -> dict[str, Any]:
    """Keep the authoritative board and settings used by list and campaign cards."""
    card = {key: job[key] for key in (
        "job_id", "run_id", "kind", "status", "campaign_id", "cell_index", "commit_seq", "created_at",
        "started_at", "last_progress_at", "ended_at", "outcome", "elapsed_seconds", "progress_age_seconds",
        "rerun_of_job_id", "pause_reason", "replay_status", "export_status", "allowed_actions", "cost",
        "slow", "snapshot_kind", "snapshot",
    )}
    card["recovered"] = bool(job["recovered"])
    card["repaired"] = bool(job["repaired"])
    card["config"] = {key: job["config"][key] for key in (
        "players", "run_id", "seed", "max_turns", "git_sha", "cost_budget",
    ) if key in job["config"]}
    return card


def read_jobs(
    store: JobStore, where: str, params: tuple = (), *, page_size: int | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Only pass static SQL clauses here. User input goes in params."""
    with store.connect() as db:
        db.execute("BEGIN")
        rows = [dict(row) for row in db.execute(f"""
            SELECT jobs.*, commits.commit_seq, commits.snapshot_path, commits.snapshot_sha256
            FROM jobs LEFT JOIN commits ON commits.rowid=(
                SELECT rowid FROM commits WHERE job_id=jobs.job_id ORDER BY commit_seq DESC LIMIT 1
            ) WHERE {where}""", params)]
        if not rows:
            return [], False
        more = page_size is not None and len(rows) > page_size
        if more:
            # The lookahead row is only a cursor. Do not read another game's
            # files or involve its budget in the current page.
            rows = rows[:page_size]
        ids = [job["job_id"] for job in rows]
        marks = ",".join("?" for _ in ids)
        pauses = {row["job_id"]: [dict(row)] for row in db.execute(
            f"SELECT * FROM pauses WHERE job_id IN ({marks})", ids
        )}
        budgets, costs = read_job_spending(db, rows)

    # Commit paths are immutable. Close the transaction before reading files.
    now = time.time()
    for job in rows:
        job_id = job["job_id"]
        job["config"] = json.loads(job.pop("config_json"))
        job["outcome"] = json.loads(job.pop("outcome_json") or "null")
        job["cost"] = costs[job_id]
        job["pauses"] = pauses.get(job_id, [])
        job["allowed_actions"] = allowed_actions(job["status"])
        path, digest = job.pop("snapshot_path"), job.pop("snapshot_sha256")
        job["snapshot"] = committed_snapshot(store, job["run_id"], path, digest) if path else _preview(job["config"])
        job["snapshot_kind"] = "committed" if path else "initial_preview"
        job["budget"] = budgets[job_id]
        job["commit_seq"] = job["commit_seq"] or 0
        job["elapsed_seconds"] = max(0, (job["ended_at"] or now) - job["started_at"]) if job["started_at"] else None
        job["progress_age_seconds"] = max(0, now - job["last_progress_at"]) if job["last_progress_at"] else None
        last = job["last_progress_at"] or job["started_at"] or job["created_at"]
        job["slow"] = job["status"] == "running" and now - last > 300
    return rows, more
