"""Frozen v2 campaigns; append-only seed blocks and deterministic cyclic seats."""
from __future__ import annotations

import hashlib
import json
import random
import time
from typing import Any

from monopoly_telemetry.writer_jsonl import atomic_write
from .execution_policy import MODELS, VERSION
from .job_store import JobBatch, JobStore, encode, read_state
from .player_config import default_provider_for_model
from .response_policy import policy_manifest
from .worker import build_identity


def player_specs(models: list[str] | None = None, effort: str = "medium") -> list[dict[str, Any]]:
    if models is None:
        models = MODELS
    if len(models) != 4 or any(model not in MODELS for model in models) or effort not in {"low", "medium", "high"}:
        raise ValueError("Choose four supported models and low, medium, or high effort")
    return [{"player_id": f"p{i+1}", "name": model.split("/")[1], "openrouter_model_id": model,
             "reasoning": {"effort": effort}, "provider": default_provider_for_model(model)} for i, model in enumerate(models)]


def run_config(seed: int, run_id: str, models: list[str] | None = None, effort: str = "medium",
               max_turns: int | None = None, *, identity: dict[str, Any] | None = None) -> dict[str, Any]:
    return {**(identity or build_identity()), "seed": seed, "run_id": run_id, "players": player_specs(models, effort),
            "max_turns": max_turns, "max_trade_exchanges": 20, "max_auction_actions": 200,
            "execution_policy_version": VERSION, "response_policy": policy_manifest()}


def current_preflight(report: Any, identity: dict[str, Any]) -> bool:
    if not isinstance(report, dict) or report.get("passed") is not True:
        return False
    checked = report.get("created_at")
    now = time.time()
    return (isinstance(checked, (int, float)) and now - 6 * 3600 <= checked <= now
            and all(report.get(key) == identity[key] for key in ("git_sha", "image_digest")))


def freeze(store: JobStore, config: dict[str, Any]) -> dict[str, Any]:
    from .research_registry import validate_campaign_config
    validate_campaign_config(config)
    if config.get("execution_policy_version") != VERSION:
        raise ValueError("Campaign execution policy must match the current runner")
    import re
    if not re.fullmatch(r"[A-Za-z0-9_-]+", config["campaign_id"]):
        raise ValueError("Unsafe campaign ID")
    identity = build_identity()
    seeds = config.get("seeds", [])
    if not seeds or len(set(seeds)) != len(seeds) or any(type(seed) is not int or not 0 <= seed < 2**32 for seed in seeds):
        raise ValueError("Provide distinct preregistered unsigned 32-bit seeds")
    if config.get("max_turns") is not None or config.get("seat_permutation") != "cyclic_4":
        raise ValueError("Full games require uncapped cyclic_4 configuration")
    if config.get("model_roster") != "frontier_2026q4_medium_4lab" or config.get("max_trade_exchanges", 20) != 20 or config.get("max_auction_actions", 200) != 200:
        raise ValueError("Cloud v2 requires the registered Q4 roster and unchanged negotiation limits")
    if config.get("rerun_policy") != {"max_reruns_per_cell": 1, "same_seed_and_seats": True} or config.get("billing", {}).get("enforcement") != "observe" or config.get("repetitions_per_seed") != 1:
        raise ValueError("Cloud v2 requires the frozen rerun and observational billing policies")
    campaign_id = config["campaign_id"]
    raw = encode(config)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        preflight = read_state(db, "preflight")
        if not current_preflight(preflight, identity):
            raise ValueError("A passing preflight on current code within six hours is required")
        existing = db.execute("SELECT * FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone()
        if existing:
            if existing["config_sha256"] != digest:
                raise ValueError("Frozen campaign is immutable; use an amendment")
            return dict(existing)
        db.execute("INSERT INTO campaigns VALUES(?,?,?,?,?,?,?)", (campaign_id, raw, digest, "frozen", time.time(), identity["git_sha"], identity["image_digest"]))
        insert_cells(db, campaign_id, seeds, config["execution_order_seed"], 0)
        # Publish the campaign only after all frozen evidence is durable. A crash
        # between these writes rolls back the ledger and cannot enqueue cells.
        atomic_write(store.root / "campaigns" / campaign_id / "campaign.json", raw.encode())
        atomic_write(store.root / "campaigns" / campaign_id / "preflight.json", encode(preflight).encode())
        from .research_registry import research_dir
        sources = ("monopoly_long_v1_model_rosters.json", "monopoly_long_v1_seed_registry.json", "seed_exclusions.json")
        hashes = {name: hashlib.sha256((research_dir() / name).read_bytes()).hexdigest() for name in sources}
        atomic_write(store.root / "campaigns" / campaign_id / "freeze_manifest.json", encode({**identity, "registry_sha256": hashes, "config_sha256": digest}).encode())
    store.audit("freeze", {"campaign_id": campaign_id, "config_sha256": digest})
    return store.rows("SELECT * FROM campaigns WHERE campaign_id=?", (campaign_id,))[0]


def planned_cells(campaign_id: str, seeds: list[int], order_seed: int, start: int = 0) -> list[dict[str, Any]]:
    """Use the same cell identity, rotation and rank for review, freeze and amendments."""
    matrix = [(seed, MODELS[offset:] + MODELS[:offset]) for seed in seeds for offset in range(4)]
    order = list(range(len(matrix)))
    random.Random(order_seed).shuffle(order)
    ranks = {index + start: rank + start for rank, index in enumerate(order)}
    cells = []
    for index, (seed, models) in enumerate(matrix, start):
        suffix = hashlib.sha256(encode([seed, models, None]).encode()).hexdigest()[:10]
        cells.append({"campaign_id": campaign_id, "cell_index": index, "run_id": f"{campaign_id}-{index}-{suffix}",
                      "seed": seed, "execution_rank": ranks[index], "models_by_seat": models, "status": "planned_not_started"})
    return cells


def insert_cells(db: Any, campaign_id: str, seeds: list[int], order_seed: int, start: int) -> None:
    db.executemany(
        "INSERT INTO cells(campaign_id,cell_index,run_id,seed,seat_order_json,execution_rank,status) VALUES(?,?,?,?,?,?,'queued')",
        ((campaign_id, cell["cell_index"], cell["run_id"], cell["seed"], encode(cell["models_by_seat"]), cell["execution_rank"])
         for cell in planned_cells(campaign_id, seeds, order_seed, start)),
    )


def amend(store: JobStore, campaign_id: str, seeds: list[int], reason: str) -> None:
    if not reason.strip() or not seeds or len(set(seeds)) != len(seeds) or any(type(s) is not int or not 0 <= s < 2**32 for s in seeds):
        raise ValueError("An amendment needs a reason and distinct unsigned 32-bit seeds")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        config = db.execute("SELECT config_json,status FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone()
        if not config:
            raise KeyError(campaign_id)
        if config["status"] not in {"frozen", "running", "paused"}:
            raise ValueError("Only an open, frozen campaign can be amended")
        old = db.execute("SELECT seed FROM cells WHERE campaign_id=?", (campaign_id,)).fetchall()
        if set(seeds) & {r[0] for r in old}:
            raise ValueError("Seed already registered")
        start = len(old)
        insert_cells(db, campaign_id, seeds, json.loads(config["config_json"])["execution_order_seed"], start)
        index = db.execute("SELECT COUNT(*) FROM campaign_amendments WHERE campaign_id=?", (campaign_id,)).fetchone()[0]
        db.execute("INSERT INTO campaign_amendments VALUES(?,?,?,?,?,?)", (campaign_id, index, reason, encode({"add_seeds": seeds}), encode(list(range(start, start+4*len(seeds)))), time.time()))


def create_cell_job(store: JobStore | JobBatch, cell: dict[str, Any], *,
                    identity: dict[str, Any] | None = None) -> dict[str, Any]:
    return store.create_job(
        run_config(cell["seed"], cell["run_id"], json.loads(cell["seat_order_json"]), identity=identity),
        kind="campaign", key=f"cell:{cell['campaign_id']}:{cell['cell_index']}",
        campaign_id=cell["campaign_id"], cell_index=cell["cell_index"], rank=cell["execution_rank"],
    )


def enqueue_cells(batch: JobBatch, campaign_id: str | None = None) -> None:
    cells = batch.db.execute("""SELECT cells.*,git_sha,image_digest FROM cells JOIN campaigns USING(campaign_id)
        WHERE campaigns.status='running' AND cells.job_id IS NULL AND cells.status='queued'
        AND (? IS NULL OR cells.campaign_id=?) ORDER BY cells.execution_rank""",
        (campaign_id, campaign_id)).fetchall()
    if not cells:
        return
    identity = build_identity()
    for cell in cells:
        if any(cell[key] != identity.get(key) for key in ("git_sha", "image_digest")):
            if cell["not_started_reason"] != "code_identity_mismatch":
                batch.db.execute("""UPDATE cells SET not_started_reason='code_identity_mismatch'
                    WHERE campaign_id=? AND cell_index=?""", (cell["campaign_id"], cell["cell_index"]))
            continue
        create_cell_job(batch, dict(cell), identity=identity)
