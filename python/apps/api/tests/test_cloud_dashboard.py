"""Dashboard totals, section isolation and authenticated export downloads."""
import asyncio
import json

from monopoly_arena.cloud_campaign import run_config
from monopoly_arena.finalizer import finalize
from monopoly_telemetry.export import unpack_verified

from test_campaign_setup import prepare, save


def validate(value, definition):
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from monopoly_arena.research_registry import research_dir
    schemas = research_dir().parent / "schemas"
    registry = Registry().with_resources((path.name, Resource.from_contents(json.loads(path.read_text()))) for path in schemas.glob("*.json"))
    Draft202012Validator({"$ref": "cloud.schema.json#/$defs/" + definition}, registry=registry).validate(value)


def test_dashboard_counts_all_rows_and_separates_sections(setup_client):
    client, store, _ = setup_client
    for index in range(52):
        job = store.create_job(run_config(index, f"single-{index}"), kind="single", key=f"s-{index}")
        if index == 0:
            store.execute("UPDATE jobs SET archived=1,status='completed' WHERE job_id=?", (job["job_id"],))
    for index in range(3):
        store.create_job(run_config(index, f"test-{index}", max_turns=5), kind="smoke", key=f"t-{index}")
    campaign = save(client, prepare(client)).json()
    client.post(f"/api/campaigns/{campaign['campaign_id']}/run", json={})
    view = client.get("/api/dashboard").json()
    validate(view, "dashboard")
    assert view["totals"] == {"games": 51, "tests": 3, "campaigns": 1, "exports": 0}
    assert view["activity"]["queued"] == 58
    assert len(view["recent_jobs"]) == 6 and len(view["recent_campaigns"]) == 1
    page = client.get("/api/jobs?kind=single").json()
    assert len(page["jobs"]) == page["next_cursor"] == 50
    url = "/api/jobs?kind=single&view=cards"
    packed = client.get(url, headers={"Accept-Encoding": "gzip"})
    assert packed.headers["content-encoding"] == "gzip" and packed.headers["cache-control"] == "no-store"
    cards = packed.json()
    validate(cards, "jobCards")
    assert cards["next_cursor"] == page["next_cursor"]
    assert cards["workspace"] == {"demo": False, "account_stop": False}
    for card, job in zip(cards["jobs"], page["jobs"], strict=True):
        assert card["config"]["players"] == job["config"]["players"]
        assert all(card[key] == job[key] for key in ("job_id", "snapshot", "allowed_actions", "cost", "status"))
    store.set_state("account_stop", {"reason": "paused"})
    uncompressed = client.get(url, headers={"Accept-Encoding": "gzip;q=0, identity"})
    assert "content-encoding" not in uncompressed.headers
    assert uncompressed.json()["workspace"]["account_stop"]
    last = client.get("/api/jobs?kind=single&cursor=50").json()
    assert len(last["jobs"]) == 1 and last["next_cursor"] is None
    assert len({job["run_id"] for job in page["jobs"] + last["jobs"]}) == 51
    store.execute("UPDATE jobs SET archived=1 WHERE job_id=?", (last["jobs"][0]["job_id"],))
    assert client.get("/api/jobs?kind=single").json()["next_cursor"] is None
    assert {job["kind"] for job in client.get("/api/jobs?kind=smoke").json()["jobs"]} == {"smoke"}
    assert len(client.get("/api/jobs?kind=single&archived=true").json()["jobs"]) == 2
    assert not store.rows("SELECT * FROM calls")


def test_export_library_survives_refresh_and_downloads_verified_packages(setup_client, tmp_path):
    client, store, _ = setup_client
    campaign = save(client, prepare(client)).json()
    path = f"/api/campaigns/{campaign['campaign_id']}"
    exports = [client.post(path + "/export", json={}).json()["export_id"] for _ in range(2)]
    refreshed = client.get(path).json()
    assert [row["revision"] for row in refreshed["exports"]] == [2, 1]
    assert {row["export_id"] for row in refreshed["exports"]} == set(exports)
    for kind in ["single", "smoke"]:
        job = store.create_job(run_config(42, f"export-{kind}", max_turns=5), kind=kind, key=f"export-{kind}")
        client.post(f"/api/jobs/{job['job_id']}/cancel", json={})
        # Diagnostic finalization has no provider client/calls. Never finalize a live writer.
        asyncio.run(finalize(store, job["job_id"]))
    library = client.get("/api/exports").json()
    assert len(library) == 4 and {entry["run_kind"] for entry in library} == {"single", "smoke", "campaign"}
    assert all("campaign_config_json" not in row for row in library)
    for index, entry in enumerate(library):
        validate(entry, "exportEntry")
        assert entry["display_name"]
        assert client.get(entry["source_url"].replace("/games/", "/api/jobs/").replace("/campaigns/", "/api/campaigns/")).status_code == 200
        response = client.get(entry["download_url"])
        assert response.status_code == 200 and len(response.content) == entry["bytes"]
        archive = tmp_path / f"package-{index}.zip"
        archive.write_bytes(response.content)
        unpack_verified(archive, tmp_path / f"verified-{index}")
    overview = client.get("/api/dashboard").json()
    validate(overview, "dashboard")
    assert overview["totals"]["exports"] == 4 and len(overview["recent_exports"]) == 4
    assert not store.rows("SELECT * FROM calls")


def test_dashboard_remains_session_protected_and_export_token_scope_stays_narrow(setup_client):
    client, _, _ = setup_client
    client.cookies.clear()
    assert client.get("/api/dashboard").status_code == 401
    bearer = {"Authorization": "Bearer test-export"}
    assert client.get("/api/dashboard", headers=bearer).status_code == 401
    assert client.get("/api/exports", headers=bearer).status_code == 200
    assert client.post("/api/campaigns/prepare", json={"name": "No session"}, headers=bearer).status_code == 401


def test_cards_match_full_views_without_loading_games_or_ledgers(setup_client):
    from test_campaign_budget_queries import traced
    from monopoly_arena.journal import Journal

    client, store, _ = setup_client
    saved = save(client, prepare(client)).json()
    path = f"/api/campaigns/{saved['campaign_id']}"
    frozen = client.get("/api/campaigns?view=cards").json()
    assert frozen["campaigns"][0]["readiness"] == saved["readiness"]
    assert frozen["preflight"]["passed"]
    assert client.post(path + "/run", json={}).is_success
    job = store.rows("SELECT * FROM jobs ORDER BY created_at DESC LIMIT 1")[0]
    journal = Journal(store, job["job_id"], store.claim(job["job_id"]))
    snapshot = client.get(f"/api/jobs/{job['job_id']}").json()["snapshot"]
    with journal.transition("advance", snapshot={**snapshot, "turn_index": 23}):
        pass
    full = client.get("/api/dashboard").json()
    with traced(store) as statements:
        cards = client.get("/api/dashboard?view=cards").json()
        listing = client.get("/api/campaigns?view=cards").json()
    assert not any("FROM calls" in sql for sql in statements)
    validate(cards, "dashboardCards")
    validate(listing, "campaignCards")
    assert cards["activity"] == full["activity"]
    assert cards["totals"] == full["totals"]
    assert cards["recent_campaigns"] == listing["campaigns"][:1]
    assert [c["campaign_id"] for c in listing["campaigns"]] == [c["campaign_id"] for c in client.get("/api/campaigns").json()]
    for row, detail in zip(cards["recent_jobs"], full["recent_jobs"], strict=True):
        assert row["job_id"] == detail["job_id"] and row["status"] == detail["status"]
        assert row["campaign_name"] == saved["display_name"]
        assert row["turn_index"] == (23 if row["job_id"] == job["job_id"] else None)
        assert row["models"] == [p["openrouter_model_id"] for p in detail["config"]["players"]]
    for cell, detail in zip(cards["recent_campaigns"][0]["cells"], full["recent_campaigns"][0]["cells"], strict=True):
        assert cell["job_status"] == detail["game"]["status"]
        assert cell["cell_index"] == detail["cell_index"]
    store.pause(job["job_id"], "operator")
    assert client.get("/api/dashboard?view=cards").json()["activity"]["paused"] == 1
    full_campaign = client.get(path).json()
    detail_cards = client.get(path + "?view=cards").json()
    validate(detail_cards, "campaignDetailCards")
    assert "config_json" not in detail_cards and "config_json" in full_campaign
    assert detail_cards["readiness"] == full_campaign["readiness"]
    for name, entry in full_campaign["config"]["research_freeze"].items():
        assert detail_cards["config"]["research_freeze"][name] == {k: v for k, v in entry.items() if k != "content"}
    for card, original in zip(detail_cards["cells"], full_campaign["cells"], strict=True):
        assert card["game"]["snapshot"] == original["game"]["snapshot"]
        assert card["allowed_actions"] == original["allowed_actions"]
        assert card["models_by_seat"] == original["models_by_seat"]
