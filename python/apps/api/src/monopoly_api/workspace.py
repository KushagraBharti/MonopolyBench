"""Read-only projections for the cloud campaign index, dashboard and export library."""
from __future__ import annotations

import json
import sqlite3

from monopoly_arena.campaign_setup import readiness
from monopoly_arena.job_store import JobStore, read_state

from .job_views import committed_snapshot


def connection_summary(db: sqlite3.Connection):
    report = read_state(db, "preflight")
    return {key: report[key] for key in ("passed", "created_at") if key in report} if report else None


def campaign_summary(row: dict) -> dict:
    key = row["campaign_id"]
    return {"campaign_id": key, "status": row["status"], "display_name": row["config"].get("study_label") or key}


def campaign_cards(store: JobStore, db: sqlite3.Connection, records: list[dict]) -> list[dict]:
    """Load tile state together, without reading boards, prompts or ledgers."""
    cards = {row["campaign_id"]: {**campaign_summary(row), "cells": []} for row in records}
    keys = tuple(key for key, card in cards.items() if card["status"] != "draft")
    if not keys:
        return list(cards.values())
    marks = ",".join("?" for _ in keys)
    for cell in db.execute(f"""
        SELECT c.campaign_id,c.cell_index,c.execution_rank,c.status,c.job_id,c.not_started_reason,
               j.status AS job_status FROM cells c LEFT JOIN jobs j ON c.job_id=j.job_id
        WHERE c.campaign_id IN ({marks}) ORDER BY c.campaign_id,c.execution_rank""", keys):
        item = dict(cell)
        key = item.pop("campaign_id")
        cards[key]["cells"].append(item)

    for record in records:
        card = cards[record["campaign_id"]]
        if card["status"] == "frozen" or (card["status"] != "running" and any(not c["job_id"] for c in card["cells"])):
            card["readiness"] = readiness(store, record)
    return list(cards.values())


def _campaign_names(db: sqlite3.Connection, rows: list[dict]) -> dict[str, str | None]:
    # A frozen config includes the entire seed draw and game matrix. Joining it
    # to every exported game used to copy and parse that matrix once per game.
    keys = {row["campaign_id"] for row in rows if row["campaign_id"]}
    if not keys:
        return {}
    marks = ",".join("?" for _ in keys)
    sql = f"SELECT campaign_id,config_json FROM campaigns WHERE campaign_id IN ({marks})"
    return {key: json.loads(config or "{}").get("study_label") for key, config in db.execute(sql, tuple(keys))}


def export_entries(db: sqlite3.Connection, campaign_id: str | None = None, *, limit: int = -1):
    rows = [dict(row) for row in db.execute("""
        SELECT exports.*,jobs.kind AS job_kind,jobs.run_id,jobs.cell_index,
               COALESCE(jobs.campaign_id,CASE WHEN exports.scope='campaign' THEN exports.scope_id END) AS campaign_id
        FROM exports LEFT JOIN jobs ON exports.scope='job' AND exports.scope_id=jobs.job_id
        WHERE (? IS NULL OR (exports.scope='campaign' AND exports.scope_id=?))
        ORDER BY exports.created_at DESC,exports.export_id DESC LIMIT ?""", (campaign_id, campaign_id, limit))]
    names = _campaign_names(db, rows)
    for row in rows:
        campaign_name = names.get(row["campaign_id"])
        if row["scope"] == "campaign":
            row["display_name"] = campaign_name or row["scope_id"]
            row["run_kind"] = "campaign"
            row["source_url"] = "/campaigns/" + row["scope_id"]
        else:
            row["run_kind"] = row["job_kind"]
            if row["job_kind"] == "campaign":
                number = row["cell_index"] + 1 if row["cell_index"] is not None else ""
                row["display_name"] = f"Game {number}" + (f" · {campaign_name}" if campaign_name else "")
            else:
                row["display_name"] = "Model test" if row["job_kind"] == "smoke" else "Single game"
            row["source_url"] = "/games/" + row["scope_id"]
        row["download_url"] = "/api/exports/" + row["export_id"] + "/download"
    return rows


def recent_job_cards(store: JobStore, db: sqlite3.Connection):
    rows = [dict(row) for row in db.execute("""
        SELECT j.job_id,j.kind,j.cell_index,j.status,j.created_at,j.export_status,j.config_json,
            j.campaign_id,j.run_id,latest.snapshot_path,latest.snapshot_sha256
        FROM jobs j LEFT JOIN commits latest ON latest.rowid=(
            SELECT rowid FROM commits WHERE job_id=j.job_id ORDER BY commit_seq DESC LIMIT 1
        )
        WHERE j.archived=0 ORDER BY j.created_at DESC,j.job_id DESC LIMIT 6""")]
    names = _campaign_names(db, rows)
    for row in rows:
        run_id, path, digest = row.pop("run_id"), row.pop("snapshot_path"), row.pop("snapshot_sha256")
        board = committed_snapshot(store, run_id, path, digest) if path else None
        row["turn_index"] = board.get("turn_index") if board else None
        row["models"] = [p["openrouter_model_id"] for p in json.loads(row.pop("config_json"))["players"]]
        campaign_id = row.pop("campaign_id")
        row["campaign_name"] = names.get(campaign_id) or campaign_id
    return rows
