"""Recorded spend at the worker boundary. HTTP is always local to MockTransport."""
import asyncio
from contextlib import aclosing
from functools import partial
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from monopoly_arena.budget import budget_status, check_budget
from monopoly_arena.cloud_client import CloudClient
from monopoly_arena.execution_policy import OperationalPause
from monopoly_arena.job_store import JobStore, encode


def job(store, name="game", *, budget=None, campaign=None, rerun_of=None):
    config = {"run_id": name, "seed": 7, "git_sha": "test", "image_digest": "test"}
    if budget is not None:
        config["cost_budget"] = budget
    return store.create_job(config, kind="campaign" if campaign else "single", key=name,
                            campaign_id=campaign, rerun_of=rerun_of)["job_id"]


def mock_gateway(monkeypatch, respond):
    monkeypatch.setenv("MB_DISK_RESERVE_GB", "0")
    monkeypatch.setenv("MB_TEST_MODE", "1")
    monkeypatch.setenv("MB_OPENROUTER_BASE_URL", "http://127.0.0.1")
    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))


@pytest.mark.parametrize("limit", [0, True, "1"], ids=["zero", "boolean", "numeric-text"])
def test_invalid_saved_budget_cannot_authorize_spending(tmp_path, limit):
    store = JobStore(tmp_path)
    target = job(store, budget=limit)
    with pytest.raises(ValueError, match="positive finite USD"):
        check_budget(store, target)


def test_shared_spend_includes_failed_jobs_and_takes_priority_over_missing_cost(tmp_path):
    store = JobStore(tmp_path)
    store.execute("INSERT INTO campaigns(campaign_id,config_json) VALUES('shared',?)", (encode({"cost_budget": 1}),))
    original = job(store, "original", campaign="shared")
    rerun = job(store, "rerun", campaign="shared", rerun_of=original)
    target = job(store, budget=2, campaign="shared")
    unrelated = job(store, "other")
    with store.connect() as db:
        db.execute("UPDATE jobs SET status='failed',archived=1 WHERE job_id=?", (original,))
        db.executemany("INSERT INTO calls(call_id,job_id,state,total_cost,cost_status) VALUES(?,?,?,?,?)", [
            ("first", original, "failed", 0.25, "known"),
            ("retry", original, "responded", 0.5, "known"),
            ("rerun", rerun, "responded", 0.5, "known"),
            ("partial", target, "responded", None, "known"),  # A malformed settled row has no usable amount.
            ("outside", unrelated, "responded", 10, "known"),
        ])
    status = budget_status(store, target)
    assert status["reason"] == "budget" and status["detail"].startswith("Campaign")
    assert status["scopes"] == [
        {"scope": "job", "limit": 2, "known_total": 0, "unaccounted_calls": 1, "in_flight_calls": 0},
        {"scope": "campaign", "limit": 1, "known_total": 1.25, "unaccounted_calls": 1, "in_flight_calls": 0},
    ]


def test_partial_charge_blocks_siblings_and_transport_retry_after_settlement(tmp_path, monkeypatch):
    store = JobStore(tmp_path)
    store.execute("INSERT INTO campaigns(campaign_id,config_json) VALUES('shared',?)", (encode({"cost_budget": 1}),))
    target = job(store, campaign="shared")
    sibling = job(store, "sibling", campaign="shared")
    observed = []

    def interrupted(request):
        observed.append(budget_status(store, sibling))
        # A provider can report a partial charge even on a failed request.
        return httpx.Response(200, json={"error": {"message": "interrupted"}, "usage": {"cost": 0.25}})

    mock_gateway(monkeypatch, interrupted)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    async def run():
        async with aclosing(CloudClient(store, target)) as client:
            client.begin_decision("interrupted")
            with pytest.raises(OperationalPause) as exc:
                await client.create_chat_completion(model="test", messages=[])
            assert exc.value.reason == "budget_unknown"

    asyncio.run(run())
    in_flight, = observed
    assert not in_flight["blocked"] and in_flight["scopes"][0]["in_flight_calls"] == 1
    settled = budget_status(store, sibling)
    assert settled["reason"] == "budget_unknown"
    assert settled["scopes"] == [
        {"scope": "campaign", "limit": 1, "known_total": 0.25, "unaccounted_calls": 1, "in_flight_calls": 0},
    ]
    assert store.rows("SELECT state FROM calls") == [{"state": "failed"}]


def test_replaying_saved_completion_preserves_the_generation_charge(tmp_path, monkeypatch):
    store = JobStore(tmp_path)
    target = job(store, budget=1)
    payload = {"model": "test", "messages": [], "provider": {"only": ["openai"]}}
    requests = []

    def respond(request):
        requests.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json={"data": {"is_byok": True, "upstream_inference_cost": 1}})
        assert json.loads(request.content) == payload
        return httpx.Response(200, json={"model": "test", "provider": "openai", "id": "gen", "usage": {"cost": 0}})

    mock_gateway(monkeypatch, respond)

    async def run():
        async with aclosing(CloudClient(store, target)) as client:
            client.begin_decision("saved")
            first = await client.create_chat_completion(**payload)
            intent = client.directory / f"{first.call_id}.intent.json"
            assert json.loads(intent.read_text())["payload"] == payload
            await client.get_generation("gen")
            assert budget_status(store, target)["reason"] == "budget"
        async with aclosing(CloudClient(store, target)) as recovered:
            recovered.begin_decision("saved")
            assert (await recovered.create_chat_completion(**payload)).call_id == first.call_id
            recovered.begin_decision("new")
            with pytest.raises(OperationalPause) as exc:
                await recovered.create_chat_completion(**payload)
            assert exc.value.reason == "budget"

    asyncio.run(run())
    assert requests == ["POST", "GET"]
    assert store.rows("SELECT total_cost FROM calls") == [{"total_cost": 1}]
    assert store.job(target)["status"] == "queued" and not store.rows("SELECT * FROM pauses")


def test_crash_after_response_write_recovers_missing_ledger_charge(tmp_path, monkeypatch):
    store = JobStore(tmp_path)
    target = job(store, budget=1)
    payload = {"model": "test", "messages": [], "provider": {"only": ["openai"]}}

    def respond(request):
        return httpx.Response(200, json={"model": "test", "provider": "openai", "usage": {"cost": 1}})

    def crash(*args):
        raise RuntimeError("before ledger update")

    mock_gateway(monkeypatch, respond)

    async def run():
        async with aclosing(CloudClient(store, target)) as client:
            client.begin_decision("saved")
            monkeypatch.setattr(client, "_record_result", crash)
            with pytest.raises(RuntimeError, match="before ledger update"):
                await client.create_chat_completion(**payload)
        async with aclosing(CloudClient(store, target)) as recovered:
            recovered.begin_decision("saved")
            assert (await recovered.create_chat_completion(**payload)).ok
            with pytest.raises(OperationalPause) as exc:
                recovered.boundary()
            assert exc.value.reason == "budget"

    asyncio.run(run())
    assert store.rows("SELECT state, total_cost FROM calls") == [{"state": "responded", "total_cost": 1}]
