"""Campaign responses read the shared budget ledger once and stay fail-closed."""
from contextlib import contextmanager

import pytest

from monopoly_arena.budget import budget_status, campaign_budget_statuses
from monopoly_arena.cloud_campaign import run_config
from monopoly_arena.job_store import JobStore, encode

from test_campaign_setup import campaign_path


@contextmanager
def traced(store):
    statements: list[str] = []
    original = store.connect

    @contextmanager
    def connect():
        with original() as db:
            db.set_trace_callback(statements.append)
            yield db

    store.connect = connect
    try:
        yield statements
    finally:
        del store.connect


def add_call(store, job_id, call_id, amount, status="known"):
    store.execute("INSERT INTO calls(call_id,job_id,state,total_cost,cost_status) VALUES(?,?,'responded',?,?)",
                  (call_id, job_id, amount, status))


def test_campaign_and_job_pages_share_budget_and_include_off_page_spend(setup_client):
    client, store, _ = setup_client
    path = campaign_path(client, seed_blocks=5, cost_budget=100.0)
    started = client.post(path + "/run").raise_for_status().json()
    campaign_id = started["campaign_id"]
    # Give each game a distinct subtotal so pooling or swapping costs is visible.
    amounts = {cell["job_id"]: (i + 1) / 100 for i, cell in enumerate(started["cells"])}
    assert len(amounts) == 20
    with store.connect() as db:
        for job_id, amount in amounts.items():
            for attempt in range(3):
                add_call(db, job_id, f"{job_id}-{attempt}", amount)

    # An archived run still contributes to the cap even when no cell points at it.
    config = {**started["cells"][0]["game"]["config"], "run_id": "earlier-run"}
    previous = store.create_job(config, kind="campaign", key="earlier", campaign_id=campaign_id)
    store.execute("UPDATE jobs SET archived=1 WHERE job_id=?", (previous["job_id"],))
    add_call(store, previous["job_id"], "previous", 0.25)
    expected = sum(amounts.values()) * 3 + 0.25
    for url in [path, f"/api/jobs?campaign={campaign_id}"]:
        with traced(store) as statements:
            response = client.get(url).raise_for_status().json()
        games = [c["game"] for c in response["cells"]] if "cells" in response else response["jobs"]
        assert {game["job_id"] for game in games} == amounts.keys()
        for game in games:
            assert game["cost"]["known_total"] == pytest.approx(amounts[game["job_id"]] * 3)
            scope, = game["budget"]["scopes"]
            assert scope["scope"] == "campaign" and scope["known_total"] == pytest.approx(expected)
            assert not game["budget"]["blocked"]
        if "cells" in response:
            assert response["readiness"]["can_start"]
        assert sum("FROM calls" in sql for sql in statements) == 1
        assert len(statements) < len(amounts), "query count should not scale with the number of games"

    add_call(store, previous["job_id"], "missing", None, "missing")
    view = client.get(path).json()
    assert {cell["game"]["budget"]["reason"] for cell in view["cells"]} == {"budget_unknown"}
    assert not view["readiness"]["can_start"]
    assert any("missing or unknown cost" in reason for reason in view["readiness"]["reasons"])
    assert client.post(path + "/run", json={}).status_code == 409


def test_malformed_charges_stay_visible_as_incomplete_on_job_and_account(setup_client):
    client, store, _ = setup_client
    config = {**run_config(42, "capped"), "cost_budget": 1}
    job = store.create_job(config, kind="single", key="capped")["job_id"]
    for i, amount in enumerate((0, -0.5, "bad", float("inf"))):
        add_call(store, job, f"charge-{i}", amount)
    detail = client.get(f"/api/jobs/{job}").raise_for_status().json()
    cost = detail["cost"]
    assert client.get("/api/status").json()["cost"] == cost
    assert cost["calls"] == 4 and cost["known_total"] == 0
    assert cost["unknown_calls"] + cost["missing_calls"] == 3
    assert detail["budget"]["reason"] == "budget_unknown"
    assert detail["budget"]["scopes"][0]["unaccounted_calls"] == 3


def test_batched_statuses_match_indexed_single_job_reads(tmp_path):
    store = JobStore(tmp_path)
    store.execute("INSERT INTO campaigns(campaign_id,config_json) VALUES('shared',?)", (encode({"cost_budget": 1}),))
    config = {"seed": 7, "git_sha": "test", "image_digest": "test"}
    capped = store.create_job({**config, "run_id": "capped", "cost_budget": 0.5}, kind="smoke", key="capped", campaign_id="shared")["job_id"]
    plain = store.create_job({**config, "run_id": "plain"}, kind="smoke", key="plain", campaign_id="shared")["job_id"]
    store.create_job({**config, "run_id": "invalid", "cost_budget": -1}, kind="smoke", key="invalid", campaign_id="shared")
    store.create_job({**config, "run_id": "other"}, kind="smoke", key="other")
    add_call(store, capped, "a", 0.5)
    add_call(store, plain, "b", 0.25)
    add_call(store, plain, "c", None, "unknown")
    with traced(store) as statements:
        statuses = campaign_budget_statuses(store, "shared")
        assert list(statuses) == [capped, plain]
        for job_id, status in statuses.items():
            assert status == budget_status(store, job_id)
    assert statuses[capped]["reason"] == "budget" and statuses[plain]["reason"] == "budget_unknown"
    # Inspect the queries these paths actually issued, including both indexes.
    with store.connect() as db:
        for sql in statements:
            if sql.lstrip().upper().startswith("SELECT"):
                plan = " ".join(row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + sql))
                assert "SCAN calls" not in plan and "SCAN jobs" not in plan, plan
