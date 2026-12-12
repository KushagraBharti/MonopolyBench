from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import shutil
import time

from fastapi import APIRouter, FastAPI, HTTPException, Request, WebSocket
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from monopoly_arena.cloud_campaign import freeze, amend, run_config
from monopoly_arena.campaign_setup import prepare as prepare_campaign, create as create_campaign, readiness
from monopoly_arena.campaign_controls import pause_campaign, run_campaign, cancel_campaign, start_cell
from monopoly_arena.budget import BudgetStatus, account_cost, budget_status, campaign_budget_statuses
from monopoly_arena.cloud_preflight import preflight
from monopoly_arena.execution_policy import MODELS, MAX_ACTIVE_GAMES, data_root, matches_provider_mode, provider_mode
from monopoly_arena.job_store import JobStore
from monopoly_telemetry.inventory import file_fingerprint
from .auth import Auth, COOKIE, SESSION_SECONDS
from .live import live, LiveHub
from .cloud_readers import CloudReaders
from .job_views import allowed_actions, committed_snapshot, job_card, read_jobs
from .paths import resolve_repo_root
from .responses import view_response


def _omit_frozen_content(config: dict) -> None:
    # The canonical preparation was persisted before projecting the response.
    for entry in (config.get("research_freeze") or {}).values():
        entry.pop("content", None)


class Login(BaseModel):
    password: str


class GameSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    models: list[str] = Field(default_factory=lambda: list(MODELS), min_length=4, max_length=4)
    effort: str = "medium"
    cost_budget: float | None = Field(default=None, gt=0, allow_inf_nan=False, strict=True)


class Smoke(GameSettings):
    max_turns: int = Field(default=5, ge=5, le=10, strict=True)
    count: int = Field(default=1, ge=1, le=20, strict=True)


class SingleGame(GameSettings):
    max_turns: int | None = Field(default=None, ge=1, le=10000, strict=True)


class Launch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preparation_id: str
    idempotency_key: str = Field(min_length=8, max_length=128)


class Amendment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seeds: list[StrictInt]
    reason: str


class CampaignSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    seed_blocks: int = Field(default=1, ge=1, le=20, strict=True)
    concurrency: int = Field(default=4, ge=1, le=MAX_ACTIVE_GAMES, strict=True)
    cost_budget: float | None = Field(default=None, gt=0, allow_inf_nan=False, strict=True)


def create_cloud_app(root: Path | None = None, *, reads: APIRouter | None = None) -> FastAPI:
    store = JobStore(root or data_root())
    auth = Auth()
    app = FastAPI(title="MonopolyBench cloud", docs_url=None, redoc_url=None, openapi_url=None)
    app.middleware("http")(auth.middleware)
    app.state.store = store
    hub = LiveHub(store)
    readers = CloudReaders(store)

    @app.exception_handler(KeyError)
    async def missing(_: Request, exc: KeyError):
        return JSONResponse({"detail": "Not found"}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid(_: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/api/health")
    def health():
        from monopoly_arena.worker import build_identity
        return {"ok": True, "mode": "cloud", "git_sha": build_identity()["git_sha"]}

    @app.post("/api/auth/login")
    def login(body: Login, request: Request):
        response = JSONResponse({"ok": True})
        response.set_cookie(COOKIE, auth.login(body.password), httponly=True, secure=auth.cookie_secure(request), samesite="lax", max_age=SESSION_SECONDS)
        return response

    @app.post("/api/auth/logout")
    def logout(request: Request):
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, secure=auth.cookie_secure(request), httponly=True, samesite="lax")
        return response

    @app.get("/api/status")
    def status():
        with store.connect() as db:
            db.execute("BEGIN")
            state = {r["key"]: json.loads(r["value_json"]) for r in db.execute(
                "SELECT key,value_json FROM account_state WHERE key IN ('account_stop','drain','preflight')"
            )}
            workers = db.execute("SELECT count(*) FROM jobs WHERE status='running'").fetchone()[0]
            cost = account_cost(db)
        return {
            "demo": provider_mode() == "demo", "account_stop": state.get("account_stop"), "drain": state.get("drain", False),
            "free_disk": shutil.disk_usage(store.root).free, "active_workers": workers, "cost": cost,
            "preflight": state.get("preflight"), "models": MODELS,
        }

    @app.get("/api/jobs")
    def jobs(request: Request, status: str | None = None, kind: str | None = None, campaign: str | None = None,
             search: str = "", cursor: int = 0, archived: bool = False, view: str = ""):
        cursor = max(0, cursor)
        pattern = f"%{search}%"
        rows, more = read_jobs(store, """(? IS NULL OR status=?) AND (? IS NULL OR kind=?)
            AND (? IS NULL OR campaign_id=?) AND archived=? AND (run_id LIKE ? OR config_json LIKE ? OR campaign_id LIKE ?)
            ORDER BY jobs.created_at DESC,jobs.job_id LIMIT 51 OFFSET ?""",
            (status, status, kind, kind, campaign, campaign, int(archived), pattern, pattern, pattern, cursor),
            page_size=50)
        next_cursor = cursor + 50 if more else None
        if view == "cards":
            return view_response(request, {"jobs": [job_card(row) for row in rows], "next_cursor": next_cursor,
                "workspace": {"demo": provider_mode() == "demo", "account_stop": bool(store.state("account_stop"))}})
        return {"jobs": rows, "next_cursor": next_cursor}

    @app.get("/api/jobs/{job_id}")
    def detail(job_id: str):
        result, _ = read_jobs(store, "jobs.job_id=?", (job_id,))
        if not result:
            raise KeyError(job_id)
        return result[0]

    def resume_reasons(job: dict, budgets: dict[str, BudgetStatus] | None = None) -> list[str]:
        config = json.loads(job["config_json"])
        if "provider_mode" in config and not matches_provider_mode(config["provider_mode"]):
            return ["The server provider mode differs from the reviewed game."]
        check = readiness(store, {
            "status": "paused", "config": {"seeds": [job["seed"]]},
            "git_sha": job["git_sha"], "image_digest": job["image_digest"],
        }, require_study=job["campaign_id"] is not None)
        budget = (budgets or {}).get(job["job_id"]) or budget_status(store, job["job_id"])
        reasons = check["reasons"]
        if budget["blocked"]:
            reasons.append(budget["detail"])
        return reasons

    @app.post("/api/jobs/{job_id}/{action}")
    def control(job_id: str, action: str):
        job = store.job(job_id)
        if action not in allowed_actions(job["status"]):
            raise HTTPException(409, "Action is not allowed in this state")
        if action == "pause":
            store.pause(job_id, "operator", expected_status=job["status"])
        elif action == "resume":
            reasons = resume_reasons(job)
            if reasons:
                raise HTTPException(409, " ".join(reasons))
            store.resume(job_id, individual=bool(job["campaign_id"]), expected_reason=job["pause_reason"])
        elif action == "cancel":
            with store.connect() as db:
                changed = db.execute("UPDATE jobs SET status='cancelled',ended_at=? WHERE job_id=? AND status=?", (time.time(), job_id, job["status"])).rowcount
                if not changed:
                    raise HTTPException(409, "Job state changed; refresh before retrying")
        elif action == "archive":
            store.execute("UPDATE jobs SET archived=1 WHERE job_id=?", (job_id,))
        store.audit(action, {"job_id": job_id}, "dashboard")
        return detail(job_id)

    @app.post("/api/resume-all")
    def resume_all():
        # Clearing the account stop is the owner's intent. Only account/provider pauses
        # resume here; operator and campaign holds keep their own Resume/Run controls.
        store.set_state("account_stop", None)
        campaigns = {row["campaign_id"]: row["status"] for row in store.rows("SELECT campaign_id,status FROM campaigns")}
        budgets: dict[str, dict[str, BudgetStatus]] = {}
        waiting, skipped = [], []
        for job in store.rows("SELECT * FROM jobs WHERE status='paused' ORDER BY created_at,job_id"):
            job_id, campaign_id = job["job_id"], job["campaign_id"]
            if job["pause_reason"] == "operator":
                reasons = ["Paused by the operator. Resume this game individually."]
            elif campaign_id and (job["pause_reason"] == "campaign_operator" or campaigns.get(campaign_id) != "running" and not store.state("individual_start:" + job_id)):
                reasons = ["Held by its campaign. Run the campaign or start this game from the campaign page."]
            else:
                if campaign_id and campaign_id not in budgets:
                    budgets[campaign_id] = campaign_budget_statuses(store, campaign_id)
                reasons = resume_reasons(job, budgets.get(campaign_id))
            if reasons:
                skipped.append({"job_id": job_id, "reasons": reasons})
                continue
            try:
                store.resume(job_id, expected_reason=job["pause_reason"])
            except ValueError:
                waiting.append(job_id)
        store.audit("resume_all", {"waiting_for_worker": waiting, "skipped": [entry["job_id"] for entry in skipped]}, "dashboard")
        return {"ok": True, "waiting_for_worker": waiting, "skipped": skipped}

    def prepare_games(body: Smoke | SingleGame, kind: str, summary: bool):
        preparation = secrets.token_hex(16)
        mode = provider_mode()
        configs = []
        for i in range(body.count if isinstance(body, Smoke) else 1):
            config = run_config(secrets.randbits(32), f"{kind}-{preparation}-{i}", body.models, body.effort, body.max_turns)
            config["provider_mode"] = mode
            if body.cost_budget is not None:
                config["cost_budget"] = body.cost_budget
            configs.append(config)
        result = {"preparation_id": preparation, "kind": kind, "configs": configs, "created_at": time.time(), "cost_estimate": None, "preflight": store.state("preflight")}
        store.set_state("prepare:"+preparation, result)
        if summary:
            return {"preparation_id": preparation, "configs": configs, "created_at": result["created_at"],
                    "demo": mode == "demo"}
        return result

    @app.post("/api/smoke/prepare")
    def prepare(body: Smoke, summary: bool = False):
        return prepare_games(body, "smoke", summary)

    @app.post("/api/games/prepare")
    def prepare_single(body: SingleGame, summary: bool = False):
        return prepare_games(body, "single", summary)

    def launch_games(body: Launch, kind: str, summary: bool):
        prepared = store.state("prepare:"+body.preparation_id)
        if not prepared:
            raise HTTPException(404, "Preparation not found")
        if prepared.get("kind", "smoke") != kind:
            raise HTTPException(409, "This preparation belongs to a different run type.")
        if any(not matches_provider_mode(config.get("provider_mode")) for config in prepared["configs"]):
            raise HTTPException(409, "The provider mode differs from review. Check the server mode and prepare the game again.")
        from monopoly_arena.worker import build_identity
        identity = build_identity()
        if any(config.get(key) != identity[key] for config in prepared["configs"] for key in ("git_sha", "image_digest")):
            raise HTTPException(409, "The app was updated after review. Prepare the game again.")
        with store.admission() as batch:
            db = batch.db
            key = "launch:" + body.idempotency_key
            previous = db.execute("SELECT value_json FROM account_state WHERE key=?", (key,)).fetchone()
            if previous and json.loads(previous[0]) != body.preparation_id:
                raise ValueError("Idempotency key already belongs to another preparation")
            db.execute("INSERT OR IGNORE INTO account_state VALUES(?,?,?)", (key, json.dumps(body.preparation_id), time.time()))
            jobs = [batch.create_job(config, kind=kind, key=f"{kind}:{body.preparation_id}:{i}")
                    for i, config in enumerate(prepared["configs"])]
        store.audit(kind + "_launch", {"jobs": [j["job_id"] for j in jobs]}, "dashboard")
        return [{"job_id": job["job_id"]} if summary else detail(job["job_id"]) for job in jobs]

    @app.post("/api/smoke")
    def smoke(body: Launch, summary: bool = False):
        return launch_games(body, "smoke", summary)

    @app.post("/api/games")
    def single(body: Launch, summary: bool = False):
        return launch_games(body, "single", summary)

    def campaign_file(campaign_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", campaign_id):
            raise HTTPException(400, "Invalid campaign id")
        return resolve_repo_root() / "campaigns" / f"{campaign_id}.json"

    def connection_summary():
        report = store.state("preflight")
        return {key: report[key] for key in ("passed", "created_at") if key in report} if report else None

    def campaign_card(row: dict):
        # The lists need tile state, not the game, its controls or its ledger.
        key = row["campaign_id"]
        cells = [] if row["status"] == "draft" else store.rows("""SELECT c.cell_index,c.execution_rank,c.status,c.job_id,c.not_started_reason,
            j.status AS job_status FROM cells c LEFT JOIN jobs j ON c.job_id=j.job_id
            WHERE c.campaign_id=? ORDER BY c.execution_rank""", (key,))
        card = {"campaign_id": key, "status": row["status"], "cells": cells,
                "display_name": json.loads(row["config_json"]).get("study_label") or key}
        if row["status"] == "frozen" or (row["status"] != "running" and any(not c["job_id"] for c in cells)):
            card["readiness"] = readiness(store, row)
        return card

    @app.get("/api/campaigns")
    def campaigns(summary: bool = False, view: str = ""):
        frozen = {row["campaign_id"]: row for row in store.rows("SELECT * FROM campaigns")}
        for path in (resolve_repo_root() / "campaigns").glob("*.json"):
            config = json.loads(path.read_text())
            if config.get("campaign_config_version") == "long_horizon_campaign_config_v2":
                frozen.setdefault(config["campaign_id"], {"campaign_id": config["campaign_id"], "status": "draft", "config_json": json.dumps(config)})
        if summary:
            return [{"campaign_id": key, "status": row["status"],
                     "display_name": json.loads(row["config_json"]).get("study_label") or key}
                    for key, row in frozen.items()]
        if view == "cards":
            return {"campaigns": [campaign_card(row) for row in frozen.values()], "preflight": connection_summary()}
        return [campaign(campaign_id) for campaign_id in frozen]

    @app.post("/api/campaigns/prepare")
    def campaign_prepare(body: CampaignSettings, request: Request, summary: bool = False):
        prepared = prepare_campaign(store, **body.model_dump())
        if not summary:
            return prepared
        _omit_frozen_content(prepared["config"])
        return view_response(request, prepared)

    @app.post("/api/campaigns/create")
    def campaign_create(body: Launch, summary: bool = False):
        campaign_id = create_campaign(store, body.preparation_id, body.idempotency_key)
        return {"campaign_id": campaign_id} if summary else campaign(campaign_id)

    @app.get("/api/campaigns/{campaign_id}")
    def campaign_page(campaign_id: str, request: Request, view: str = ""):
        result = campaign(campaign_id)
        if view != "cards":
            return result
        result.pop("config_json", None)
        result.pop("amendments", None)
        _omit_frozen_content(result["config"])
        for cell in result["cells"]:
            cell.pop("seat_order_json", None)
            if cell["game"]:
                cell["game"] = job_card(cell["game"])
        return view_response(request, result)

    def campaign_record(campaign_id: str):
        rows = store.rows("SELECT * FROM campaigns WHERE campaign_id=?", (campaign_id,))
        if rows:
            return rows[0]
        path = campaign_file(campaign_id)
        if not path.exists():
            raise KeyError(campaign_id)
        return {"campaign_id": campaign_id, "status": "draft", "config": json.loads(path.read_text()), "cells": []}

    def campaign(campaign_id: str):
        result = campaign_record(campaign_id)
        if result["status"] != "draft":
            result["config"] = json.loads(result["config_json"])
            result["cells"] = store.rows("SELECT * FROM cells WHERE campaign_id=? ORDER BY execution_rank", (campaign_id,))
            result["amendments"] = store.rows("SELECT * FROM campaign_amendments WHERE campaign_id=?", (campaign_id,))
        result["display_name"] = result["config"].get("study_label") or campaign_id
        games = {}
        ids = tuple(cell["job_id"] for cell in result["cells"] if cell["job_id"])
        if ids:
            marks = ",".join("?" for _ in ids)
            current, _ = read_jobs(store, f"jobs.job_id IN ({marks})", ids)
            games = {job["job_id"]: job for job in current}
        for cell in result["cells"]:
            cell["models_by_seat"] = json.loads(cell["seat_order_json"])
            cell["game"] = games[cell["job_id"]] if cell["job_id"] else None
            cell["job_status"] = cell["game"]["status"] if cell["game"] else None
            cell["allowed_actions"] = cell["game"]["allowed_actions"] if cell["game"] else (["start"] if cell["status"] != "cancelled" and result["status"] not in {"done", "cancelled"} else [])
        budgets = {key: job["budget"] for key, job in games.items()}
        result["readiness"] = readiness(store, result, budgets=budgets)
        result["allowed_actions"] = [] if result["status"] in {"draft", "done", "cancelled"} else ["run", "pause", "cancel"]
        result["exports"] = export_entries(campaign_id)
        return result

    @app.post("/api/campaigns/{campaign_id}/cells/{cell_index}/start")
    def campaign_cell_start(campaign_id: str, cell_index: int, request: Request, view: str = ""):
        current = campaign_record(campaign_id)
        if current["status"] in {"draft", "done", "cancelled"}:
            raise HTTPException(409, "This campaign cannot start games.")
        check = readiness(store, current)
        if not check["can_start"]:
            raise HTTPException(409, " ".join(check["reasons"]))
        start_cell(store, campaign_id, cell_index)
        return campaign_page(campaign_id, request, view)

    @app.post("/api/campaigns/{campaign_id}/freeze")
    def freeze_campaign(campaign_id: str):
        if os.getenv("MB_DEMO") == "1":
            raise HTTPException(409, "Demo mode supports smoke games only; use a separate volume for research campaigns")
        return freeze(store, json.loads(campaign_file(campaign_id).read_text()))

    @app.post("/api/campaigns/{campaign_id}/amend")
    def amend_campaign(campaign_id: str, body: Amendment):
        amend(store, campaign_id, body.seeds, body.reason)
        return campaign(campaign_id)

    @app.post("/api/campaigns/{campaign_id}/{action}")
    def campaign_control(campaign_id: str, action: str, request: Request, view: str = ""):
        current = campaign_record(campaign_id)
        if action not in {"run", "pause", "cancel"} or current["status"] == "draft":
            if action == "export" and current["status"] != "draft":
                from monopoly_arena.campaign_export import export_campaign
                return {"export_id": export_campaign(store, campaign_id)}
            raise HTTPException(409, "Freeze the campaign before running it")
        if current["status"] in {"done", "cancelled"}:
            raise HTTPException(409, "This campaign has finished or was cancelled.")
        if action == "run":
            check = readiness(store, current)
            if not check["can_start"]:
                raise HTTPException(409, " ".join(check["reasons"]))
            run_campaign(store, campaign_id)
        elif action == "pause":
            pause_campaign(store, campaign_id)
        else:
            cancel_campaign(store, campaign_id)
        return campaign_page(campaign_id, request, view)

    @app.post("/api/preflight/run")
    async def run_preflight():
        return await preflight(store)

    @app.get("/api/preflight/latest")
    def latest_preflight():
        return store.state("preflight")

    @app.get("/api/exports")
    def exports():
        return export_entries()

    def export_entries(campaign_id: str | None = None, limit: int = -1):
        rows = store.rows("""SELECT exports.*,jobs.kind AS job_kind,jobs.run_id,jobs.cell_index,
            COALESCE(jobs.campaign_id,CASE WHEN exports.scope='campaign' THEN exports.scope_id END) AS campaign_id,
            campaigns.config_json AS campaign_config_json
            FROM exports LEFT JOIN jobs ON exports.scope='job' AND exports.scope_id=jobs.job_id
            LEFT JOIN campaigns ON campaigns.campaign_id=COALESCE(jobs.campaign_id,CASE WHEN exports.scope='campaign' THEN exports.scope_id END)
            WHERE (? IS NULL OR (exports.scope='campaign' AND exports.scope_id=?))
            ORDER BY exports.created_at DESC,exports.export_id DESC LIMIT ?""", (campaign_id, campaign_id, limit))
        for row in rows:
            config_json = row.pop("campaign_config_json")
            campaign_name = json.loads(config_json).get("study_label") if config_json else None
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

    def recent_job_cards():
        rows = store.rows("""SELECT j.job_id,j.kind,j.cell_index,j.status,j.created_at,j.export_status,j.config_json,
            c.config_json AS campaign_config, j.campaign_id, j.run_id, latest.snapshot_path, latest.snapshot_sha256
            FROM jobs j LEFT JOIN campaigns c ON c.campaign_id=j.campaign_id
            LEFT JOIN commits latest ON latest.rowid=(
                SELECT rowid FROM commits WHERE job_id=j.job_id ORDER BY commit_seq DESC LIMIT 1
            )
            WHERE j.archived=0 ORDER BY j.created_at DESC,j.job_id DESC LIMIT 6""")
        for row in rows:
            run_id, path, digest = row.pop("run_id"), row.pop("snapshot_path"), row.pop("snapshot_sha256")
            board = committed_snapshot(store, run_id, path, digest) if path else None
            row["turn_index"] = board.get("turn_index") if board else None
            row["models"] = [p["openrouter_model_id"] for p in json.loads(row.pop("config_json"))["players"]]
            campaign_id = row.pop("campaign_id")
            row["campaign_name"] = json.loads(row.pop("campaign_config") or "{}").get("study_label") or campaign_id
        return rows

    @app.get("/api/dashboard")
    def dashboard(view: str = ""):
        groups = store.rows("SELECT kind,status,COUNT(*) AS count FROM jobs WHERE archived=0 GROUP BY kind,status")
        totals = {"games": sum(g["count"] for g in groups if g["kind"] == "single"),
                  "tests": sum(g["count"] for g in groups if g["kind"] == "smoke"),
                  "campaigns": store.rows("SELECT COUNT(*) AS count FROM campaigns")[0]["count"],
                  "exports": store.rows("SELECT COUNT(*) AS count FROM exports")[0]["count"]}
        activity = {name: sum(g["count"] for g in groups if g["status"] == name)
                    for name in ("running", "queued", "paused", "finalizing", "recovering")}
        recent_campaigns = store.rows("SELECT * FROM campaigns ORDER BY frozen_at DESC,campaign_id DESC LIMIT 4")
        if view == "cards":
            jobs_view = recent_job_cards()
            campaigns_view = [campaign_card(row) for row in recent_campaigns]
        else:
            jobs_view, _ = read_jobs(store, "archived=0 ORDER BY jobs.created_at DESC,jobs.job_id DESC LIMIT 6")
            campaigns_view = [campaign(row["campaign_id"]) for row in recent_campaigns]
        return {"totals": totals, "activity": activity,
                "recent_jobs": jobs_view, "recent_campaigns": campaigns_view,
                "recent_exports": export_entries(limit=6),
                "status": {"active_workers": activity["running"], "account_stop": store.state("account_stop"),
                           **({"demo": provider_mode() == "demo"} if view == "cards" else {}),
                           "drain": store.state("drain", False), "free_disk": shutil.disk_usage(store.root).free,
                           "preflight": connection_summary()}}

    @app.get("/api/exports/{export_id}/download")
    def download(export_id: str):
        rows = store.rows("SELECT * FROM exports WHERE export_id=?", (export_id,))
        if not rows or not Path(rows[0]["path"]).is_file():
            raise KeyError(export_id)
        store.audit("export_download", {"export_id": export_id})
        return FileResponse(rows[0]["path"], media_type="application/zip", filename=f"{export_id}.zip")

    @app.get("/api/jobs/{job_id}/export")
    def job_export(job_id: str):
        rows = store.rows("SELECT export_id FROM exports WHERE scope='job' AND scope_id=?", (job_id,))
        if not rows:
            raise HTTPException(409, "Package is not ready")
        return download(rows[0]["export_id"])

    @app.get("/api/jobs/{job_id}/decisions")
    def decisions(job_id: str, cursor: int = 0):
        return readers.decisions(store.job(job_id), max(0, cursor))

    @app.get("/api/jobs/{job_id}/decisions/{decision_id}")
    def decision_bundle(job_id: str, decision_id: str):
        bundle = readers.bundle(store.job(job_id), decision_id)
        if bundle is None:
            raise KeyError(decision_id)
        return bundle

    @app.get("/api/jobs/{job_id}/snapshots")
    def snapshots(job_id: str, cursor: int = 0):
        store.job(job_id)
        return store.rows("SELECT commit_seq,snapshot_path,snapshot_sha256,last_event_seq FROM commits WHERE job_id=? AND snapshot_path IS NOT NULL ORDER BY commit_seq LIMIT 50 OFFSET ?", (job_id, max(0, cursor)))

    @app.get("/api/jobs/{job_id}/artifacts")
    def artifacts(job_id: str, path: str | None = None):
        job = store.job(job_id)
        if path is None:
            return readers.artifacts(job)
        entry = readers.artifact(job, path)
        root = store.root / "runs" / job["run_id"]
        source = root / path
        if root.is_symlink() or source.is_symlink() or not source.resolve().is_relative_to(root.resolve()):
            raise KeyError(path)
        if not source.is_file():
            raise ValueError("Committed artifact missing")
        end = entry["bytes"]
        actual = file_fingerprint(source, limit=end if entry.get("append") else None)
        if actual["bytes"] != end or actual["sha256"] != entry["sha256"]:
            raise ValueError("Committed artifact changed")
        if not entry.get("append"):
            return FileResponse(source)

        def committed_bytes():
            with source.open("rb") as stream:
                remaining = end
                while remaining:
                    chunk = stream.read(min(256 * 1024, remaining))
                    if not chunk:
                        raise ValueError("Committed artifact truncated")
                    remaining -= len(chunk)
                    yield chunk

        return StreamingResponse(committed_bytes(), media_type="application/x-ndjson",
                                 headers={"Content-Length": str(end)})

    @app.websocket("/api/jobs/{job_id}/ws")
    async def websocket(websocket: WebSocket, job_id: str):
        await live(websocket, job_id, store, auth, hub)

    if reads is not None:
        app.include_router(reads, prefix="/api")

    dist = resolve_repo_root() / "frontend" / "dist"
    static = StaticFiles(directory=dist, check_dir=False)
    if (dist / "assets").exists():
        # Leave session data, live streams and byte-range downloads untouched.
        app.mount("/assets", GZipMiddleware(StaticFiles(directory=dist / "assets"), compresslevel=4), name="assets")

    @app.get("/{path:path}")
    async def frontend(path: str, request: Request):
        if path.startswith("api/") or not (dist / "index.html").exists():
            raise HTTPException(404)
        if Path(path).suffix in {".png", ".webp", ".svg", ".ico", ".webmanifest"}:
            # Revalidate unversioned files with the session on every visit.
            response = await static.get_response(path, request.scope)
            response.headers["Cache-Control"] = "private, no-cache"
            return response
        return FileResponse(dist / "index.html")

    return app
