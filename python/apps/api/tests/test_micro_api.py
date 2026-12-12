from __future__ import annotations

import asyncio
import json

from fastapi.testclient import TestClient
import pytest

from monopoly_api import main as api_main
from monopoly_api import micro as api_micro
from monopoly_api.settings import Settings
from monopoly_arena import OpenRouterResult
from monopoly_arena.schema_registry import schema_validator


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


class StreamingOpenRouter:
    def __init__(self, *_: object, stream_callback: object | None = None, **__: object) -> None:
        self._stream_callback = stream_callback

    async def create_chat_completion(self, **_: object) -> OpenRouterResult:
        if callable(self._stream_callback):
            await self._stream_callback({"type": "reasoning_delta", "text": "reason"})
            await self._stream_callback({"type": "tool_arguments_delta", "text": '{"action":"buy_property"}'})
        return _tool_call_result("buy_property", {"private_thought": "reason"})

    async def aclose(self) -> None:
        return None


def _tool_call_result(name: str, args: dict[str, object]) -> OpenRouterResult:
    payload_args = {
        **args,
        "public_message": args.get("public_message", ""),
        "private_thought": args.get("private_thought", "test"),
    }
    response_json = {
        "id": "resp-1",
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(payload_args, separators=(",", ":"), ensure_ascii=True),
                            },
                        }
                    ],
                }
            }
        ],
    }
    return OpenRouterResult(
        ok=True,
        status_code=200,
        response_json=response_json,
        error=None,
        error_type=None,
        request_id="req-1",
        request_payload_raw=None,
        response_text=json.dumps(response_json, separators=(",", ":"), ensure_ascii=True),
    )


def test_catalog_routes_and_missing_scenario(client):
    payload = client.get("/micro/scenarios").json()
    cards = client.get("/micro/scenarios?view=cards").json()
    schema_validator("micro_scenario.schema.json").evolve(schema={"$ref": "micro_scenario.schema.json#/$defs/catalog"}).validate(cards)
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


def test_micro_run_and_stream_agree_on_isolated_artifacts(client, tmp_path):
    request = {"scenario_id": VERMONT, "openrouter_model_id": MODEL, "name": "Alpha", "reasoning": {"effort": "medium"}}
    direct = client.post("/micro/run", json=request).json()
    events = _events(client.post("/micro/run/stream", json=request))
    assert [data["type"] for name, data in events if name == "llm_delta"] == ["reasoning_delta", "tool_arguments_delta"]
    assert events[-2][0] == "result" and events[-1] == ("status", {"state": "complete"})
    streamed = events[-2][1]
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
        assert (tmp_path / "runs" / "micro" / run_id / "scenario.json").exists()
        assert not (tmp_path / "runs" / run_id).exists()
        assert (tmp_path / "quality_check" / "micro" / run_id).exists()


def _events(response):
    assert response.status_code == 200
    return [(event.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
            for event, data in (part.splitlines() for part in response.text.strip().split("\n\n"))]


def test_micro_batch_stream_runs_in_limited_waves(client, monkeypatch):
    monkeypatch.setattr(api_micro, "MICRO_BATCH_PARALLEL_LIMIT", 1)
    request = {"openrouter_model_ids": [MODEL], "scenario_ids": [VERMONT, ILLINOIS]}
    direct = client.post("/micro/batches", json=request).json()
    events = _events(client.post("/micro/batches/stream", json=request))
    assert events[0][1]["parallel_limit"] == 1
    assert [item["wave_scenario_ids"] for _, item in events if item.get("state") == "wave_started"] == [[VERMONT], [ILLINOIS]]
    for scenario in request["scenario_ids"]:
        names = [name for name, data in events if data.get("scenario_id") == scenario]
        assert names == ["scenario_started", "llm_delta", "llm_delta", "scenario_result"]
    assert events[-2][0] == "batch_result"
    for batch in (direct, events[-2][1]):
        leaderboard = client.get(f"/micro/batches/{batch['batch_id']}/leaderboard").json()
        assert leaderboard == batch["leaderboard"]
        schema_validator("micro_result.schema.json").evolve(schema={"$ref": "micro_result.schema.json#/$defs/leaderboard"}).validate(leaderboard)
        assert leaderboard["rows"][0]["scenario_count"] == 2


def test_stream_preflights_all_waves_before_constructing_a_client(client, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(api_micro, "OpenRouterClient", lambda **kw: calls.append(kw))
    monkeypatch.setattr(api_micro, "MICRO_BATCH_PARALLEL_LIMIT", 1)
    events = _events(client.post("/micro/batches/stream", json={
        "openrouter_model_ids": [MODEL], "scenario_ids": [VERMONT, QUARANTINED],
    }))
    assert not calls and not (tmp_path / "runs").exists()
    assert len(events) == 1 and events[0][0] == "error"
    assert QUARANTINED in events[0][1]["message"]
    empty = _events(client.post("/micro/batches/stream", json={"openrouter_model_ids": [MODEL], "scenario_ids": []}))
    assert not calls and empty[0][0] == "error" and "at least one scenario" in empty[0][1]["message"]


def test_stream_disconnect_closes_active_clients_and_skips_later_waves(client, monkeypatch):
    closed = []

    class Blocked(StreamingOpenRouter):
        async def create_chat_completion(self, **kwargs):
            await self._stream_callback({"type": "reasoning_delta", "text": "started"})
            await asyncio.Event().wait()

        async def aclose(self):
            closed.append(self)

    monkeypatch.setattr(api_micro, "OpenRouterClient", Blocked)
    monkeypatch.setattr(api_micro, "MICRO_BATCH_PARALLEL_LIMIT", 1)

    async def disconnect(stream):
        async for chunk in stream:
            if chunk.startswith("event: llm_delta"):
                break
        await stream.aclose()
        assert len(closed) == 1
        closed.clear()

    asyncio.run(disconnect(api_micro.stream_micro_scenario(
        settings=api_main.settings, request=api_micro.MicroRunRequest(scenario_id=VERMONT, openrouter_model_id=MODEL),
    )))
    asyncio.run(disconnect(api_micro.stream_micro_batch(
        settings=api_main.settings,
        request=api_micro.MicroBatchRequest(openrouter_model_ids=[MODEL], scenario_ids=[VERMONT, ILLINOIS]),
    )))
