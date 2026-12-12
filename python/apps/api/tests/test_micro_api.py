from __future__ import annotations

import asyncio
import json

from fastapi.testclient import TestClient
import pytest
from starlette.requests import ClientDisconnect

from monopoly_api import main as api_main
from monopoly_api import micro as api_micro
from monopoly_api.settings import Settings
from monopoly_arena import OpenRouterResult
from monopoly_arena.schema_registry import schema_validator
from monopoly_microbench import catalog
from runner_scripts import Script, tool


VERMONT = "buy-or-auction-vermont-light-blue-tempo-01"
ILLINOIS = "buy-or-auction-illinois-red-completion-04"
QUARANTINED = "build-red-third-house-kentucky-05"
MODEL = "openai/gpt-oss-120b"


@pytest.fixture
def client(tmp_path, monkeypatch):
    settings = Settings(tmp_path / "runs", "127.0.0.1", 8000, tmp_path / "players.json")
    monkeypatch.setattr(api_main, "settings", settings)
    monkeypatch.setattr(api_main, "OpenRouterClient", StreamingOpenRouter)
    monkeypatch.setattr(api_micro, "OpenRouterClient", StreamingOpenRouter)
    return TestClient(api_main.app)


class StreamingOpenRouter(Script):
    def __init__(self, *_: object, stream_callback: object | None = None, **__: object) -> None:
        super().__init__(tool("buy_property", private_thought="reason"))
        self._stream_callback = stream_callback

    async def create_chat_completion(self, **kwargs: object) -> OpenRouterResult:
        if callable(self._stream_callback):
            await self._stream_callback({"type": "reasoning_delta", "text": "reason"})
            await self._stream_callback({"type": "tool_arguments_delta", "text": '{"action":"buy_property"}'})
        return await super().create_chat_completion(**kwargs)


def test_catalog_routes_and_missing_scenario(client):
    payload = client.get("/micro/scenarios", headers={"Accept-Encoding": "identity"}).json()
    response = client.get("/micro/scenarios?view=cards", headers={"Accept-Encoding": "gzip"})
    assert response.headers["content-encoding"] == "gzip"
    cards = response.json()
    validator = schema_validator("micro_scenario.schema.json").evolve(schema={"$ref": "micro_scenario.schema.json#/$defs/catalog"})
    validator.validate(cards)
    checked = client.get("/micro/scenarios?view=cards&preflight=true").json()
    validator.validate(checked)
    checks = checked.pop("preflight")
    assert checked == cards
    assert checks["suites"]["micro-v1"] == client.get("/micro/suites/micro-v1").json()["scenario_ids"]
    assert VERMONT not in checks["blocked"] and "unowned property" in checks["blocked"][QUARANTINED][0]
    assert cards["suite_ids"] == [suite["suite_id"] for suite in client.get("/micro/suites").json()["suites"]]
    for full, card in zip(payload["scenarios"], cards["scenarios"], strict=True):
        metadata = full.pop("research_metadata")
        assert card.pop("research_metadata") == {k: metadata[k] for k in ("target_capability", "expected_failure_modes")}
        assert full == card
    assert {VERMONT, "jail-cash-poor-danger-roll-15"} <= {item["scenario_id"] for item in payload["scenarios"]}
    scenario = client.get("/micro/scenarios/trade-propose-water-works-for-new-york-01").json()
    assert scenario["category"] == "TRADE_PROPOSE"
    assert scenario["decision_point"]["decision_type"] == "TRADE_PROPOSE_DECISION"
    assert client.post("/micro/run", json={"scenario_id": "does-not-exist"}).status_code == 404


def test_micro_run_and_stream_agree_on_isolated_artifacts(client, tmp_path, monkeypatch):
    def corrected():
        return Script("invented", "buy_property")

    monkeypatch.setattr(api_main, "OpenRouterClient", corrected)
    request = {"scenario_id": VERMONT, "openrouter_model_id": MODEL, "name": "Alpha", "reasoning": {"effort": "medium"}}
    direct = client.post("/micro/run?view=review", json=request).json()
    events = _events(client.post("/micro/run/stream", json=request))
    assert [data["type"] for name, data in events if name == "llm_delta"] == ["reasoning_delta", "tool_arguments_delta"]
    assert events[-2][0] == "result" and events[-1] == ("status", {"state": "complete"})
    streamed = events[-2][1]
    assert set(streamed) == {"run_id", "result"}
    assert direct["run_id"] != streamed["run_id"]
    for run in (direct, streamed):
        run_id = run["run_id"]
        payload = client.get(f"/micro/runs/{run_id}").json()
        assert payload["result"] == run["result"]
        schema_validator("micro_result.schema.json").validate(payload["result"])
        assert payload["summary"]["mode"] == "micro"
        assert payload["summary"]["scenario_id"] == VERMONT
        assert payload["summary"]["prompt_condition"] == "live_game"
        assert payload["decision_bundle"]["final_action"]["action"] == "buy_property"
        assert payload["result"]["score"]["total"] >= 0.5
        assert payload["artifact_paths"]["result"].endswith("result.json")
        if run is direct:
            review = run["review"]
            schema_validator("micro_result.schema.json").evolve(schema={"$ref": "micro_result.schema.json#/$defs/review"}).validate(review)
            assert review["validation_errors"] == payload["decision_bundle"]["attempts"][0]["validation_errors"]
            assert "invented" in review["validation_errors"][0]
            assert review["result_path"] == payload["artifact_paths"]["result"]
            assert review["summary_path"] == payload["artifact_paths"]["summary"]
            assert review["prompt_count"] == len(payload["artifact_paths"]["prompts"]) > 0
        assert (tmp_path / "runs" / "micro" / run_id / "scenario.json").exists()
        assert not (tmp_path / "runs" / run_id).exists()
        assert (tmp_path / "quality_check" / "micro" / run_id).exists()


def _events(response):
    assert response.status_code == 200
    return [(event.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
            for event, data in (part.splitlines() for part in response.text.strip().split("\n\n"))]


def _leaderboard_rows(client, batch):
    leaderboard = client.get(f"/micro/batches/{batch['batch_id']}/leaderboard").json()
    assert leaderboard == batch["leaderboard"]
    schema_validator("micro_result.schema.json").evolve(schema={"$ref": "micro_result.schema.json#/$defs/leaderboard"}).validate(leaderboard)
    return leaderboard["rows"]


def test_direct_batch_uses_one_screened_fixture_for_both_models(client, tmp_path, monkeypatch):
    expected = catalog.load_scenario(VERMONT)

    class EditingClient(StreamingOpenRouter):
        async def create_chat_completion(self, **kwargs):
            # The second model must still see the fixture screened for the first.
            monkeypatch.setattr(catalog, "scenarios_dir", lambda: tmp_path / "empty")
            return await super().create_chat_completion(**kwargs)

    monkeypatch.setattr(api_main, "OpenRouterClient", EditingClient)
    request = {"openrouter_model_ids": [MODEL, "test/model"], "scenario_ids": [VERMONT], "reasoning": {"effort": "low"}}
    batch = client.post("/micro/batches", json=request).json()
    assert {row["model"] for row in _leaderboard_rows(client, batch)} == set(request["openrouter_model_ids"])
    root = tmp_path / "runs"
    fixtures = [json.loads(path.read_bytes()) for path in (root / "micro").glob("*/scenario.json")]
    assert len(fixtures) == 2
    assert all(row["reference_policy"] == expected["reference_policy"] for row in fixtures)
    folder = root / "micro_batches" / batch["batch_id"]
    manifest = json.loads((folder / "experiment_manifest.json").read_bytes())
    assert manifest["reasoning_policy"]["request_payload"] == request["reasoning"]
    assert manifest["max_token_policy"]["max_tokens_set"] is False
    aggregate = json.loads((folder / "review_cost_aggregate.json").read_bytes())
    calls = [json.loads(line) for line in (folder / "review_cost_calls.jsonl").read_bytes().splitlines()]
    assert aggregate["per_call"] == calls
    assert aggregate["call_count"] == len(calls) == 2
    assert all(call["input_tokens"] is None for call in calls)


def test_declined_launch_identifies_the_unscored_attempt_and_stops_the_batch(client, tmp_path, monkeypatch):
    closed = []

    class Declined(StreamingOpenRouter):
        async def create_chat_completion(self, **kwargs):
            return OpenRouterResult(False, 402, None, "provider diagnostic", "http_error", None)

        async def aclose(self):
            closed.append(self)

    monkeypatch.setattr(api_main, "OpenRouterClient", Declined)
    single = client.post("/micro/run", json={"scenario_id": VERMONT, "openrouter_model_id": MODEL})
    batch = client.post("/micro/batches", json={"scenario_ids": [ILLINOIS, VERMONT], "openrouter_model_ids": [MODEL]})
    assert single.status_code == batch.status_code == 502
    root = tmp_path / "runs"
    batch_dir, = (root / "micro_batches").iterdir()
    failed = json.loads((batch_dir / "failures.jsonl").read_bytes())
    assert batch_dir.name in batch.text and failed["scenario_id"] == ILLINOIS
    assert not (batch_dir / "leaderboard.json").exists()
    assert len(closed) == len(list((root / "micro").iterdir())) == 2
    for run in (root / "micro").iterdir():
        response = batch if run.name == failed["run_id"] else single
        assert run.name in response.text and "402" in response.text and "provider diagnostic" not in response.text
        assert json.loads((run / "failure.json").read_bytes())["complete"] is False
        attempt = json.loads((run / "usage_attempts.jsonl").read_bytes())
        assert attempt["call_status"] == "received" and attempt["cost_status"] == "unknown"
        assert not (run / "actions.jsonl").exists() and not (run / "result.json").exists()


def test_failed_model_remains_visible_without_diluting_completed_scores(client, monkeypatch):
    class Mixed(StreamingOpenRouter):
        async def create_chat_completion(self, **kwargs):
            if kwargs["model"] == "test/offline":
                raise RuntimeError("disconnected after submission")
            return await super().create_chat_completion(**kwargs)

    monkeypatch.setattr(api_micro, "OpenRouterClient", Mixed)
    monkeypatch.setattr(api_micro, "MICRO_BATCH_PARALLEL_LIMIT", 1)
    events = _events(client.post("/micro/batches/stream", json={
        "openrouter_model_ids": ["test/offline", MODEL], "scenario_ids": [VERMONT, ILLINOIS],
    }))
    assert events[0][1]["parallel_limit"] == 1
    waves = [item["wave_scenario_ids"] for _, item in events if item.get("state") == "wave_started"]
    assert waves == [[VERMONT], [ILLINOIS]] * 2
    for scenario in (VERMONT, ILLINOIS):
        names = [name for name, data in events if data.get("scenario_id") == scenario and data.get("model") == MODEL]
        assert names == ["scenario_started", "llm_delta", "llm_delta", "scenario_result"]
    errors = [data for name, data in events if name == "scenario_error"]
    assert events[-2][0] == "batch_result"
    output = events[-2][1]
    saved = client.get(f"/micro/batches/{output['batch_id']}").json()
    assert saved["leaderboard"] == output["leaderboard"]
    for event, failure in zip(errors, saved["failures"], strict=True):
        assert event["model"] == failure["model"] == "test/offline"
        assert event["message"] == failure["error"]
    assert len(errors) == 2 and saved["leaderboard"]["failed_by_model"] == {"test/offline": 2}
    scored, = _leaderboard_rows(client, output)
    assert scored["model"] == MODEL and scored["scenario_count"] == 2
    assert scored["average_score"] == sum(row["score_total"] for row in saved["results"]) / 2 == 1


def test_direct_and_streamed_batches_screen_the_whole_selection_before_submission(client, monkeypatch, tmp_path):
    def unexpected(*args, **kwargs):
        pytest.fail("Provider client constructed before fixture preflight")

    monkeypatch.setattr(api_main, "OpenRouterClient", unexpected)
    monkeypatch.setattr(api_micro, "OpenRouterClient", unexpected)
    monkeypatch.setattr(api_micro, "MICRO_BATCH_PARALLEL_LIMIT", 1)
    request = {"openrouter_model_ids": [MODEL], "scenario_ids": [VERMONT, QUARANTINED]}
    direct = client.post("/micro/batches", json=request)
    assert direct.status_code == 400 and QUARANTINED in direct.json()["detail"]
    events = _events(client.post("/micro/batches/stream", json=request))
    assert not (tmp_path / "runs").exists()
    assert len(events) == 1 and events[0][0] == "error"
    assert QUARANTINED in events[0][1]["message"]
    empty = _events(client.post("/micro/batches/stream", json={"openrouter_model_ids": [MODEL], "scenario_ids": []}))
    assert empty[0][0] == "error" and "at least one scenario" in empty[0][1]["message"]
    repeated = client.post("/micro/batches", json={**request, "scenario_ids": [VERMONT, VERMONT]})
    assert repeated.status_code == 400 and "Duplicate scenario" in repeated.json()["detail"]
    repeated_models = {"openrouter_model_ids": [MODEL, MODEL], "scenario_ids": [VERMONT]}
    error, = _events(client.post("/micro/batches/stream", json=repeated_models))
    assert error[0] == "error" and "Duplicate model" in error[1]["message"]
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize(("mode", "disconnect"), [
    ("single", "send"), ("batch", "receive"), ("batch", "send"), ("batch", "between_waves"),
])
def test_stream_disconnect_closes_active_clients_and_skips_later_waves(client, monkeypatch, mode, disconnect):
    closed = []

    class Blocked(StreamingOpenRouter):
        async def create_chat_completion(self, **kwargs):
            if disconnect == "between_waves":
                return await super().create_chat_completion(**kwargs)
            await self._stream_callback({"type": "reasoning_delta", "text": "started"})
            await asyncio.Event().wait()

        async def aclose(self):
            await asyncio.sleep(0)  # Closing an HTTP connection needs a cancellation-safe checkpoint.
            closed.append(self)

    monkeypatch.setattr(api_micro, "OpenRouterClient", Blocked)
    monkeypatch.setattr(api_micro, "MICRO_BATCH_PARALLEL_LIMIT", 1)

    async def exercise():
        if mode == "single":
            response = await api_main.micro_run_stream(api_micro.MicroRunRequest(
                scenario_id=VERMONT, openrouter_model_id=MODEL,
            ))
        else:
            response = await api_main.micro_batch_stream(api_micro.MicroBatchRequest(
                openrouter_model_ids=[MODEL], scenario_ids=[VERMONT, ILLINOIS],
            ))
        dropped = asyncio.Event()

        async def receive():
            await dropped.wait()
            return {"type": "http.disconnect"}

        async def send(event):
            body = event.get("body", b"")
            marker = b"wave_complete" if disconnect == "between_waves" else b"event: llm_delta"
            if marker in body:
                dropped.set()
                if disconnect != "receive":
                    raise OSError("connection closed during send")

        scope = {"type": "http", "asgi": {"spec_version": "2.3" if disconnect == "receive" else "2.4"}}
        if disconnect == "receive":
            await response(scope, receive, send)
        else:
            with pytest.raises(ClientDisconnect):
                await response(scope, receive, send)
        assert len(closed) == 1
        root = api_main.settings.runs_dir
        run, = (root / "micro").iterdir()
        assert json.loads((run / "usage.json").read_bytes())["attempt_count"] == 1
        success = disconnect == "between_waves"
        assert (run / "result.json").exists() == success
        assert (run / "failure.json").exists() != success
        if mode == "batch":
            directory, = (root / "micro_batches").iterdir()
            report = json.loads((directory / "review_cost_aggregate.json").read_bytes())
            call, = report["per_call"]
            assert call["batch_run_id"] == run.name
            assert call["batch_status"] == ("completed" if success else "failed")
            assert not (directory / "leaderboard.json").exists()

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))
