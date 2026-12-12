from __future__ import annotations

import secrets
import os
from typing import Any, Literal
from fastapi import APIRouter, FastAPI, Request, Response, WebSocket, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from monopoly_microbench import (
    MicroBatchRequest,
    MicroRunRequest,
    get_batch as get_micro_batch,
    get_batch_leaderboard as get_micro_batch_leaderboard,
    get_run as get_micro_run,
    get_suite as get_micro_suite,
    list_suites as list_micro_suites,
    load_scenario as get_micro_scenario_detail,
)
from monopoly_microbench.catalog import ScenarioCatalog
from monopoly_microbench.runner import MicroRunError
from monopoly_api.micro import (
    MicroStream,
    run_micro_batch,
    run_micro_scenario,
    stream_micro_batch,
    stream_micro_scenario,
)
from monopoly_api.run_manager import RunManager
from monopoly_api.replay_view import replay_view
from monopoly_api.responses import view_response
from monopoly_api.settings import load_settings
from monopoly_arena import OpenRouterClient, build_player_configs

app = FastAPI(title="Monopoly LLM Benchmark API")
# Only this explicit subset of read routes is mounted under cloud authentication.
reads = APIRouter()
settings = load_settings()
run_manager = RunManager(settings.runs_dir)

# Allow local dev frontend to connect
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_origin_regex=r"^http://(localhost|127\.0\.0\.1):51\d{2}$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_local_private_network_header(request: Any, call_next: Any) -> Any:
    response = await call_next(request)
    origin = request.headers.get("origin", "")
    if origin.startswith(("http://localhost:", "http://127.0.0.1:")):
        response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response


@app.get("/health")
def health() -> dict:
    return {"ok": True}


class PlayerSpec(BaseModel):
    player_id: str
    name: str | None = None
    openrouter_model_id: str | None = None
    system_prompt: str | None = None
    reasoning: dict[str, Any] | None = None
    provider: dict[str, Any] | None = None


class StartRunRequest(BaseModel):
    seed: int | None = Field(None, strict=True)
    players: list[PlayerSpec] | None = None
    max_turns: int | None = Field(None, ge=1, strict=True)
    max_trade_exchanges: int | None = Field(None, ge=1, strict=True)
    max_auction_actions: int | None = Field(None, ge=1, strict=True)


class RecoverRunRequest(BaseModel):
    run_id: str


class ReviewLabelRequest(BaseModel):
    label_id: str | None = Field(None, min_length=1, max_length=128)
    queue_item_id: str | None = None
    reviewer_id: str | None = None
    selected_labels: list[str] = Field(default_factory=list)
    confidence: float | None = Field(None, ge=0, le=1, allow_inf_nan=False)
    notes: str | None = None
    adjudication_status: str | None = None
    gold_label: bool = False
    evidence_references: list[dict[str, Any]] = Field(default_factory=list)


class ReviewQueueItemRequest(BaseModel):
    queue_item_id: str | None = None
    decision_id: str | None = None
    event_seq: int | None = Field(default=None, ge=0, strict=True)
    turn_index: int | None = None
    player_id: str | None = None
    model_id: str | None = None
    finding_ids: list[str] = Field(default_factory=list)
    failure_ids: list[str] = Field(default_factory=list)
    severity: str | None = None
    reason_for_review: str | None = None
    suggested_labels: list[str] = Field(default_factory=list)
    reviewer_id: str | None = None


@app.post("/run/start")
async def run_start(body: StartRunRequest) -> dict:
    seed = body.seed if body.seed is not None else generate_run_seed()
    requested_players = [player.model_dump(exclude_none=True) for player in body.players] if body.players is not None else None
    try:
        players = build_player_configs(
            requested_players=requested_players,
            config_path=settings.players_config_path,
        )
        run_id = await run_manager.start_run(
            seed=seed,
            players=players,
            max_turns=body.max_turns or 200,
            max_trade_exchanges=body.max_trade_exchanges or 20,
            max_auction_actions=body.max_auction_actions or 200,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"run_id": run_id}


def generate_run_seed() -> int:
    """Generate a fresh seed once; the recorded seed keeps the run replayable."""
    return secrets.randbits(32)


@app.post("/run/recover")
async def run_recover(body: RecoverRunRequest) -> dict:
    try:
        run_id = await run_manager.recover_run(body.run_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"run_id": run_id, "recovered": True}


@app.post("/run/stop")
async def run_stop() -> dict:
    await run_manager.stop_run()
    return {"ok": True}


@app.post("/run/pause")
async def run_pause() -> dict:
    await run_manager.pause()
    return {"ok": True}


@app.post("/run/resume")
async def run_resume() -> dict:
    await run_manager.resume()
    return {"ok": True}


@app.get("/run/status")
async def run_status() -> dict:
    return run_manager.get_status()


@app.get("/run/decisions/recent")
def run_decisions_recent(limit: int = Query(50, ge=1, le=200)) -> dict:
    return {"decisions": run_manager.get_recent_decisions(limit)}


@app.get("/run/decision/{decision_id}")
def run_decision(decision_id: str) -> dict:
    return _found(run_manager.get_decision_bundle(decision_id), "Decision")


def _found(value: dict | None, name: str) -> dict:
    if value is None:
        raise HTTPException(status_code=404, detail=f"{name} not found")
    return value


@reads.get("/runs")
def runs_list(request: Request) -> Response:
    return view_response(request, run_manager.saved.list_runs())


@reads.get("/runs/{run_id}")
def runs_detail(request: Request, run_id: str, compact: bool = False) -> Response:
    return view_response(request, _found(run_manager.saved.detail("run", run_id, compact=compact), "Run"))


@reads.get("/models/{model_id:path}")
def model_detail(request: Request, model_id: str, compact: bool = False) -> Response:
    return view_response(request, _found(run_manager.saved.get_model(model_id, compact=compact), "Model"))


@reads.get("/runs/{run_id}/replay-view")
def runs_replay_view(run_id: str, request: Request) -> Response:
    files = run_manager.saved.files(run_id)
    if files is None:
        raise HTTPException(status_code=404, detail="Run not found")
    try:
        return view_response(request, replay_view(files))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail="A saved replay artifact is malformed.") from exc


@reads.get("/runs/{run_id}/decisions")
def runs_decisions(
    request: Request, run_id: str, limit: int | None = Query(None, ge=1, le=1000), cursor: int | None = Query(None, ge=0),
) -> Response:
    page_size = limit if cursor is None else (limit or 50)
    take = page_size + 1 if cursor is not None and page_size else page_size
    decisions = run_manager.get_decisions_for_run(run_id, limit=take, offset=cursor or 0)
    if decisions is None:
        raise HTTPException(status_code=404, detail="Run not found")
    result: dict[str, Any] = {"run_id": run_id, "decisions": decisions}
    if cursor is not None and page_size:
        result["next_cursor"] = cursor + page_size if len(decisions) > page_size else None
        result["decisions"] = decisions[:page_size]
    return view_response(request, result)


@reads.get("/runs/{run_id}/decisions/{decision_id}")
def runs_decision_detail(request: Request, run_id: str, decision_id: str) -> Response:
    return view_response(request, _found(run_manager.get_decision_bundle_for_run(run_id, decision_id), "Decision"))


@reads.get("/runs/{run_id}/artifacts")
def runs_artifacts(request: Request, run_id: str) -> Response:
    return view_response(request, _found(run_manager.saved.artifacts("run", run_id), "Run"))


@reads.get("/runs/{run_id}/artifacts/{artifact_name}")
def runs_artifact(request: Request, run_id: str, artifact_name: str) -> Response:
    return view_response(request, _found(run_manager.saved.artifacts("run", run_id, artifact_name), "Artifact"))


@reads.get("/runs/{run_id}/snapshots")
def runs_snapshots(request: Request, run_id: str) -> Response:
    return view_response(request, _found(run_manager.saved.snapshots(run_id), "Run"))


@reads.get("/runs/{run_id}/snapshots/{snapshot_name}")
def runs_snapshot(request: Request, run_id: str, snapshot_name: str) -> Response:
    try:
        snapshot = run_manager.saved.snapshots(run_id, snapshot_name)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return view_response(request, _found(snapshot, "Snapshot"))


@reads.get("/runs/{run_id}/review/queue")
def runs_review_queue(run_id: str) -> dict:
    return _found(run_manager.saved.reviews(run_id, "queue"), "Run")


@app.post("/runs/{run_id}/review/queue")
def runs_review_queue_create(run_id: str, body: ReviewQueueItemRequest) -> dict:
    try:
        return _found(run_manager.saved.reviews(run_id, "queue", body.model_dump()), "Run")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@reads.get("/runs/{run_id}/review/labels")
def runs_review_labels(run_id: str) -> dict:
    return _found(run_manager.saved.reviews(run_id, "labels"), "Run")


@app.post("/runs/{run_id}/review/labels")
def runs_review_label_create(run_id: str, body: ReviewLabelRequest) -> dict:
    try:
        return _found(run_manager.saved.reviews(run_id, "labels", body.model_dump()), "Run")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@reads.get("/runs/{run_id}/review/summary")
def runs_review_summary(run_id: str) -> dict:
    return _found(run_manager.saved.reviews(run_id, "summary"), "Run")


@reads.get("/batches")
def batches_list() -> dict:
    return run_manager.saved.list_batches()


@reads.get("/batches/{batch_id}")
def batch_detail(request: Request, batch_id: str, compact: bool = False) -> Response:
    return view_response(request, _found(run_manager.saved.detail("batch", batch_id, compact=compact), "Batch"))


@reads.get("/batches/{batch_id}/artifacts")
def batch_artifacts(request: Request, batch_id: str) -> Response:
    return view_response(request, _found(run_manager.saved.artifacts("batch", batch_id), "Batch"))


@reads.get("/batches/{batch_id}/artifacts/{artifact_name}")
def batch_artifact(request: Request, batch_id: str, artifact_name: str) -> Response:
    return view_response(request, _found(run_manager.saved.artifacts("batch", batch_id, artifact_name), "Artifact"))


@reads.get("/batches/{batch_id}/model_cards/{card_id}")
def batch_model_card(request: Request, batch_id: str, card_id: str) -> Response:
    return view_response(request, _found(run_manager.saved.get_batch_model_card(batch_id, card_id), "Model card"))


@app.get("/campaigns")
def campaigns_list() -> dict:
    return run_manager.saved.list_campaigns()


@app.get("/campaigns/{campaign_id}")
def campaign_detail(request: Request, campaign_id: str) -> Response:
    return view_response(request, _found(run_manager.saved.detail("campaign", campaign_id), "Campaign"))


@app.get("/campaigns/{campaign_id}/artifacts")
def campaign_artifacts(request: Request, campaign_id: str) -> Response:
    return view_response(request, _found(run_manager.saved.artifacts("campaign", campaign_id), "Campaign"))


@app.get("/campaigns/{campaign_id}/artifacts/{artifact_name}")
def campaign_artifact(request: Request, campaign_id: str, artifact_name: str) -> Response:
    return view_response(request, _found(run_manager.saved.artifacts("campaign", campaign_id, artifact_name), "Artifact"))


@reads.get("/micro/scenarios", response_model=dict)
def micro_scenarios(request: Request, view: Literal["full", "cards"] = "full", preflight: bool = False) -> Response:
    catalog = ScenarioCatalog()
    scenarios = catalog.summaries()
    if view == "full":
        return view_response(request, {"scenarios": scenarios})
    for row in scenarios:
        metadata = row.get("research_metadata")
        if metadata is not None:
            row["research_metadata"] = {key: metadata[key] for key in ("target_capability", "expected_failure_modes")}
    suites = {suite["suite_id"]: suite["scenario_ids"] for suite in catalog.suites}
    payload: dict[str, Any] = {"scenarios": scenarios, "suite_ids": list(suites)}
    if preflight:
        payload["preflight"] = {
            "schema_version": "v1",
            "suites": suites,
            "blocked": catalog.selection_errors(catalog.sources),
        }
    return view_response(request, payload)


@reads.get("/micro/suites", response_model=dict)
def micro_suites(request: Request) -> Response:
    return view_response(request, {"suites": list_micro_suites()})


@reads.get("/micro/suites/{suite_id}", response_model=dict)
def micro_suite_detail(request: Request, suite_id: str) -> Response:
    try:
        return view_response(request, get_micro_suite(suite_id))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Micro suite not found") from exc


@reads.get("/micro/scenarios/{scenario_id}", response_model=dict)
def micro_scenario_detail(request: Request, scenario_id: str) -> Response:
    try:
        return view_response(request, get_micro_scenario_detail(scenario_id))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Micro scenario not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/micro/run")
async def micro_run(body: MicroRunRequest, view: Literal["full", "review"] = "full") -> dict:
    try:
        return await run_micro_scenario(
            settings=settings,
            request=body,
            openrouter_factory=OpenRouterClient,
            review=view == "review",
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Micro scenario not found") from exc
    except MicroRunError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/micro/run/stream")
async def micro_run_stream(body: MicroRunRequest) -> MicroStream:
    return MicroStream(stream_micro_scenario(settings=settings, request=body))


@reads.get("/micro/runs/{run_id}", response_model=dict)
def micro_run_detail(request: Request, run_id: str) -> Response:
    try:
        return view_response(request, get_micro_run(run_id, runs_dir=settings.runs_dir))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Micro run not found") from exc


@app.post("/micro/batches")
async def micro_batch(body: MicroBatchRequest) -> dict:
    try:
        return await run_micro_batch(
            settings=settings,
            request=body,
            openrouter_factory=OpenRouterClient,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Micro suite or scenario not found") from exc
    except MicroRunError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/micro/batches/stream")
async def micro_batch_stream(body: MicroBatchRequest) -> MicroStream:
    return MicroStream(stream_micro_batch(settings=settings, request=body))


@reads.get("/micro/batches/{batch_id}", response_model=dict)
def micro_batch_detail(request: Request, batch_id: str) -> Response:
    try:
        return view_response(request, get_micro_batch(batch_id, runs_dir=settings.runs_dir))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Micro batch not found") from exc


@reads.get("/micro/batches/{batch_id}/leaderboard", response_model=dict)
def micro_batch_leaderboard(request: Request, batch_id: str) -> Response:
    try:
        return view_response(request, get_micro_batch_leaderboard(batch_id, runs_dir=settings.runs_dir))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Micro batch not found") from exc


@reads.get("/micro/research-reports")
def micro_research_reports() -> dict:
    return run_manager.saved.list_micro_research_reports()


@reads.get("/micro/research-reports/{report_id}")
def micro_research_report_detail(request: Request, report_id: str) -> Response:
    return view_response(request, _found(run_manager.saved.detail("report", report_id), "Micro research report"))


@reads.get("/micro/research-reports/{report_id}/artifacts")
def micro_research_report_artifacts(request: Request, report_id: str) -> Response:
    return view_response(request, _found(run_manager.saved.artifacts("report", report_id), "Micro research report"))


@reads.get("/micro/research-reports/{report_id}/artifacts/{artifact_name}")
def micro_research_report_artifact(request: Request, report_id: str, artifact_name: str) -> Response:
    return view_response(request, _found(run_manager.saved.artifacts("report", report_id, artifact_name), "Artifact"))


@app.websocket("/ws")
async def ws(websocket: WebSocket, status: bool = False) -> None:
    await websocket.accept()
    await run_manager.subscribe(websocket, status=status)

# Cloud exposes only the authenticated, job-scoped application.
if os.getenv("MB_MODE") == "cloud":
    from monopoly_api.jobs_api import create_cloud_app
    app = create_cloud_app(reads=reads)
else:
    app.include_router(reads)
