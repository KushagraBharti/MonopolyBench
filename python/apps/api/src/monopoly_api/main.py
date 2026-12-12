from __future__ import annotations

import secrets
import os
from typing import Any, Literal
from fastapi import FastAPI, WebSocket, HTTPException, Query
from fastapi import WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from monopoly_microbench import (
    MicroBatchRequest,
    MicroRunRequest,
    get_batch as get_micro_batch,
    get_batch_leaderboard as get_micro_batch_leaderboard,
    get_run as get_micro_run,
    get_suite as get_micro_suite,
    list_scenario_summaries as list_micro_scenario_summaries,
    list_suites as list_micro_suites,
    load_scenario as get_micro_scenario_detail,
)
from monopoly_api.micro import (
    run_micro_batch,
    run_micro_scenario,
    stream_micro_batch,
    stream_micro_scenario,
)
from monopoly_api.run_manager import RunManager
from monopoly_api.settings import load_settings
from monopoly_arena import OpenRouterClient, build_player_configs
from monopoly_arena.player_config import EXPECTED_PLAYER_COUNT

app = FastAPI(title="Monopoly LLM Benchmark API")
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
    seed: int | None = None
    players: list[PlayerSpec] | None = None
    max_turns: int | None = None
    max_trade_exchanges: int | None = None
    max_auction_actions: int | None = None


class RecoverRunRequest(BaseModel):
    run_id: str


class ReviewLabelRequest(BaseModel):
    queue_item_id: str | None = None
    reviewer_id: str | None = None
    selected_labels: list[str] = Field(default_factory=list)
    confidence: float | None = None
    notes: str | None = None
    adjudication_status: str | None = None
    gold_label: bool = False
    evidence_references: list[dict[str, Any]] = Field(default_factory=list)


class ReviewQueueItemRequest(BaseModel):
    queue_item_id: str | None = None
    decision_id: str | None = None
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
    requested_players = [player.model_dump(exclude_none=True) for player in body.players] if body.players else None
    try:
        players = build_player_configs(
            requested_players=requested_players,
            config_path=settings.players_config_path,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if len(players) != EXPECTED_PLAYER_COUNT:
        raise HTTPException(
            status_code=400,
            detail=f"Exactly {EXPECTED_PLAYER_COUNT} players are required for LLM runs.",
        )
    try:
        run_id = await run_manager.start_run(
            seed=seed,
            players=players,
            max_turns=max(1, int(body.max_turns or 200)),
            max_trade_exchanges=max(1, int(body.max_trade_exchanges or 20)),
            max_auction_actions=max(1, int(body.max_auction_actions or 200)),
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
def run_status() -> dict:
    return run_manager.get_status()


@app.get("/run/decisions/recent")
def run_decisions_recent(limit: int = Query(50, ge=1, le=200)) -> dict:
    return {"decisions": run_manager.get_recent_decisions(limit)}


@app.get("/run/decision/{decision_id}")
def run_decision(decision_id: str) -> dict:
    bundle = run_manager.get_decision_bundle(decision_id)
    if bundle is None:
        raise HTTPException(status_code=404, detail="Decision not found")
    return bundle


@app.get("/runs")
def runs_list() -> dict:
    return run_manager.list_runs()


@app.get("/runs/{run_id}")
def runs_detail(run_id: str) -> dict:
    run = run_manager.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return run


@app.get("/models/{model_id:path}")
def model_detail(model_id: str) -> dict:
    model = run_manager.get_model(model_id)
    if model is None:
        raise HTTPException(status_code=404, detail="Model not found")
    return model


@app.get("/runs/{run_id}/decisions")
def runs_decisions(
    run_id: str, limit: int | None = Query(None, ge=1, le=1000), cursor: int | None = Query(None, ge=0),
) -> dict:
    page_size = limit if cursor is None else (limit or 50)
    take = page_size + 1 if cursor is not None and page_size else page_size
    decisions = run_manager.get_decisions_for_run(run_id, limit=take, offset=cursor or 0)
    if decisions is None:
        raise HTTPException(status_code=404, detail="Run not found")
    result: dict[str, Any] = {"run_id": run_id, "decisions": decisions}
    if cursor is not None and page_size:
        result["next_cursor"] = cursor + page_size if len(decisions) > page_size else None
        result["decisions"] = decisions[:page_size]
    return result


@app.get("/runs/{run_id}/decisions/{decision_id}")
def runs_decision_detail(run_id: str, decision_id: str) -> dict:
    bundle = run_manager.get_decision_bundle_for_run(run_id, decision_id)
    if bundle is None:
        raise HTTPException(status_code=404, detail="Decision not found")
    return bundle


@app.get("/runs/{run_id}/artifacts")
def runs_artifacts(run_id: str) -> dict:
    artifacts = run_manager.list_run_artifacts(run_id)
    if artifacts is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return artifacts


@app.get("/runs/{run_id}/artifacts/{artifact_name}")
def runs_artifact(run_id: str, artifact_name: str) -> dict:
    artifact = run_manager.get_run_artifact(run_id, artifact_name)
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    return artifact


@app.get("/runs/{run_id}/snapshots")
def runs_snapshots(run_id: str) -> dict:
    snapshots = run_manager.list_run_snapshots(run_id)
    if snapshots is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return snapshots


@app.get("/runs/{run_id}/snapshots/{snapshot_name}")
def runs_snapshot(run_id: str, snapshot_name: str) -> dict:
    snapshot = run_manager.get_run_snapshot(run_id, snapshot_name)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Snapshot not found")
    return snapshot


@app.get("/runs/{run_id}/review/queue")
def runs_review_queue(run_id: str) -> dict:
    queue = run_manager.get_review_queue(run_id)
    if queue is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return queue


@app.post("/runs/{run_id}/review/queue")
def runs_review_queue_create(run_id: str, body: ReviewQueueItemRequest) -> dict:
    queue_item = run_manager.add_review_queue_item(run_id, body.model_dump())
    if queue_item is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return queue_item


@app.get("/runs/{run_id}/review/labels")
def runs_review_labels(run_id: str) -> dict:
    labels = run_manager.get_review_labels(run_id)
    if labels is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return labels


@app.post("/runs/{run_id}/review/labels")
def runs_review_label_create(run_id: str, body: ReviewLabelRequest) -> dict:
    label = run_manager.add_review_label(run_id, body.model_dump())
    if label is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return label


@app.get("/runs/{run_id}/review/summary")
def runs_review_summary(run_id: str) -> dict:
    summary = run_manager.get_review_summary(run_id)
    if summary is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return summary


@app.get("/batches")
def batches_list() -> dict:
    return run_manager.list_batches()


@app.get("/batches/{batch_id}")
def batch_detail(batch_id: str) -> dict:
    batch = run_manager.get_batch(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch not found")
    return batch


@app.get("/batches/{batch_id}/artifacts")
def batch_artifacts(batch_id: str) -> dict:
    artifacts = run_manager.list_batch_artifacts(batch_id)
    if artifacts is None:
        raise HTTPException(status_code=404, detail="Batch not found")
    return artifacts


@app.get("/batches/{batch_id}/artifacts/{artifact_name}")
def batch_artifact(batch_id: str, artifact_name: str) -> dict:
    artifact = run_manager.get_batch_artifact(batch_id, artifact_name)
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    return artifact


@app.get("/batches/{batch_id}/model_cards/{card_id}")
def batch_model_card(batch_id: str, card_id: str) -> dict:
    card = run_manager.get_batch_model_card(batch_id, card_id)
    if card is None:
        raise HTTPException(status_code=404, detail="Model card not found")
    return card


@app.get("/campaigns")
def campaigns_list() -> dict:
    return run_manager.list_campaigns()


@app.get("/campaigns/{campaign_id}")
def campaign_detail(campaign_id: str) -> dict:
    campaign = run_manager.get_campaign(campaign_id)
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return campaign


@app.get("/campaigns/{campaign_id}/artifacts")
def campaign_artifacts(campaign_id: str) -> dict:
    artifacts = run_manager.list_campaign_artifacts(campaign_id)
    if artifacts is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return artifacts


@app.get("/campaigns/{campaign_id}/artifacts/{artifact_name}")
def campaign_artifact(campaign_id: str, artifact_name: str) -> dict:
    artifact = run_manager.get_campaign_artifact(campaign_id, artifact_name)
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    return artifact


@app.get("/micro/scenarios")
def micro_scenarios(view: Literal["full", "cards"] = "full") -> dict:
    scenarios = list_micro_scenario_summaries()
    if view == "full":
        return {"scenarios": scenarios}
    for row in scenarios:
        metadata = row.get("research_metadata")
        if metadata is not None:
            row["research_metadata"] = {key: metadata[key] for key in ("target_capability", "expected_failure_modes")}
    return {"scenarios": scenarios, "suite_ids": [suite["suite_id"] for suite in list_micro_suites()]}


@app.get("/micro/suites")
def micro_suites() -> dict:
    return {"suites": list_micro_suites()}


@app.get("/micro/suites/{suite_id}")
def micro_suite_detail(suite_id: str) -> dict:
    try:
        return get_micro_suite(suite_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Micro suite not found") from exc


@app.get("/micro/scenarios/{scenario_id}")
def micro_scenario_detail(scenario_id: str) -> dict:
    try:
        return get_micro_scenario_detail(scenario_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Micro scenario not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/micro/run")
async def micro_run(body: MicroRunRequest) -> dict:
    try:
        return await run_micro_scenario(
            settings=settings,
            request=body,
            openrouter_factory=OpenRouterClient,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Micro scenario not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/micro/run/stream")
async def micro_run_stream(body: MicroRunRequest) -> StreamingResponse:
    return StreamingResponse(
        stream_micro_scenario(settings=settings, request=body),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/micro/runs/{run_id}")
def micro_run_detail(run_id: str) -> dict:
    try:
        return get_micro_run(run_id, runs_dir=settings.runs_dir)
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
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/micro/batches/stream")
async def micro_batch_stream(body: MicroBatchRequest) -> StreamingResponse:
    return StreamingResponse(
        stream_micro_batch(settings=settings, request=body),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/micro/batches/{batch_id}")
def micro_batch_detail(batch_id: str) -> dict:
    try:
        return get_micro_batch(batch_id, runs_dir=settings.runs_dir)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Micro batch not found") from exc


@app.get("/micro/batches/{batch_id}/leaderboard")
def micro_batch_leaderboard(batch_id: str) -> dict:
    try:
        return get_micro_batch_leaderboard(batch_id, runs_dir=settings.runs_dir)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Micro batch not found") from exc


@app.get("/micro/research-reports")
def micro_research_reports() -> dict:
    return run_manager.list_micro_research_reports()


@app.get("/micro/research-reports/{report_id}")
def micro_research_report_detail(report_id: str) -> dict:
    report = run_manager.get_micro_research_report(report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Micro research report not found")
    return report


@app.get("/micro/research-reports/{report_id}/artifacts")
def micro_research_report_artifacts(report_id: str) -> dict:
    artifacts = run_manager.list_micro_research_artifacts(report_id)
    if artifacts is None:
        raise HTTPException(status_code=404, detail="Micro research report not found")
    return artifacts


@app.get("/micro/research-reports/{report_id}/artifacts/{artifact_name}")
def micro_research_report_artifact(report_id: str, artifact_name: str) -> dict:
    artifact = run_manager.get_micro_research_artifact(report_id, artifact_name)
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    return artifact


@app.websocket("/ws")
async def ws(websocket: WebSocket) -> None:
    await websocket.accept()
    try:
        await run_manager.subscribe(websocket)
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        await websocket.send_json(
            {
                "type": "ERROR",
                "payload": {
                    "schema_version": "v1",
                    "message": "WebSocket error",
                    "details": None,
                },
            }
        )
    finally:
        await run_manager.unsubscribe(websocket)


# Cloud exposes only the authenticated, job-scoped application.
if os.getenv("MB_MODE") == "cloud":
    from monopoly_api.jobs_api import create_cloud_app
    legacy_app = app
    app = create_cloud_app()
    from fastapi.routing import APIRoute
    read_routes = []
    for route in legacy_app.routes:
        if isinstance(route, APIRoute) and route.methods == {"GET"} and route.path.startswith(("/runs", "/models", "/batches", "/micro")):
            route.path = "/api" + route.path
            from starlette.routing import compile_path
            route.path_regex, route.path_format, route.param_convertors = compile_path(route.path)
            read_routes.append(route)
    app.router.routes = read_routes + app.router.routes
