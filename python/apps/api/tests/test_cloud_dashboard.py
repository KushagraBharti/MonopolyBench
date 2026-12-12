"""Dashboard totals, section isolation and authenticated export downloads."""
import asyncio

from monopoly_arena.cloud_campaign import run_config
from monopoly_arena.finalizer import finalize
from monopoly_arena.journal import Journal
from monopoly_telemetry.export import unpack_verified

from test_campaign_budget_queries import traced
from test_campaign_setup import campaign_path, prepare, save, validate


def test_dashboard_counts_all_rows_and_separates_sections(setup_client):
    client, store, _ = setup_client
    with store.admission() as batch:
        first = batch.create_job(run_config(0, "single-0"), kind="single", key="s-0")
        for index in range(1, 52):
            batch.create_job(run_config(index, f"single-{index}"), kind="single", key=f"s-{index}")
        for index in range(3):
            batch.create_job(run_config(index, f"test-{index}", max_turns=5), kind="smoke", key=f"t-{index}")
    store.execute("UPDATE jobs SET status='completed' WHERE job_id=?", (first["job_id"],))
    assert client.post(f"/api/jobs/{first['job_id']}/archive").is_success
    assert client.post(campaign_path(client) + "/run").is_success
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
    uncompressed = client.get(url + "&search=single-51&status=queued", headers={"Accept-Encoding": "gzip;q=0, identity"})
    assert "content-encoding" not in uncompressed.headers
    assert uncompressed.json()["workspace"]["account_stop"]
    assert [j["run_id"] for j in uncompressed.json()["jobs"]] == ["single-51"]
    last = client.get(url + "&cursor=50").json()
    assert len(last["jobs"]) == 1 and last["next_cursor"] is None
    assert [j["run_id"] for j in page["jobs"] + last["jobs"]] == [f"single-{i}" for i in range(51, 0, -1)]
    first = f"/api/jobs/{last['jobs'][0]['job_id']}"
    assert client.post(first + "/cancel").json()["allowed_actions"] == ["archive"]
    assert client.post(first + "/archive").is_success
    assert client.get("/api/jobs?kind=single").json()["next_cursor"] is None
    assert {job["kind"] for job in client.get("/api/jobs?kind=smoke").json()["jobs"]} == {"smoke"}
    archived = client.get(url + "&archived=true").json()["jobs"]
    assert [job["run_id"] for job in archived] == ["single-1", "single-0"]
    assert len(client.get(url + "&archived=true&status=completed").json()["jobs"]) == 1
    assert not store.rows("SELECT * FROM calls")


def test_export_library_survives_refresh_and_downloads_verified_packages(setup_client, tmp_path):
    client, store, _ = setup_client
    path = campaign_path(client, name="Archive")
    exports = [client.post(path + "/export", json={}).json()["export_id"] for _ in range(2)]
    refreshed = client.get(path).json()
    assert [row["revision"] for row in refreshed["exports"]] == [2, 1]
    assert {row["export_id"] for row in refreshed["exports"]} == set(exports)
    other = campaign_path(client, name="Next", key="save-another-campaign")
    game = client.post(other + "/cells/0/start").raise_for_status().json()
    job_id, = [cell["job_id"] for cell in game["cells"] if cell["job_id"]]
    client.post(f"/api/jobs/{job_id}/cancel").raise_for_status()
    asyncio.run(finalize(store, job_id))
    for kind in ["single", "smoke"]:
        job = store.create_job(run_config(42, f"export-{kind}", max_turns=5), kind=kind, key=f"export-{kind}")
        assert client.post(f"/api/jobs/{job['job_id']}/cancel").json()["status"] == "cancelled"
        # Diagnostic finalization has no provider client/calls. Never finalize a live writer.
        asyncio.run(finalize(store, job["job_id"]))
    library = client.get("/api/exports").json()
    assert len(library) == 5 and {entry["run_kind"] for entry in library} == {"single", "smoke", "campaign"}
    assert [e["display_name"] for e in library if e["run_kind"] == "campaign"] == ["Game 1 · Next", "Archive", "Archive"]
    assert all("campaign_config_json" not in row for row in library)
    for index, entry in enumerate(library):
        assert entry["display_name"]
        section = "games" if entry["scope"] == "job" else "campaigns"
        assert entry["source_url"] == f"/{section}/{entry['scope_id']}"
        response = client.get(entry["download_url"])
        assert response.status_code == 200 and len(response.content) == entry["bytes"]
        if entry["scope"] == "job":
            assert client.get(f"/api/jobs/{entry['scope_id']}/export").content == response.content
        elif entry["revision"] == 1:
            # A resumed download must serve the original revision's exact bytes.
            partial = client.get(entry["download_url"], headers={"Range": "bytes=10-19"})
            assert partial.status_code == 206 and partial.content == response.content[10:20]
        archive = tmp_path / f"package-{index}.zip"
        archive.write_bytes(response.content)
        assert unpack_verified(archive, tmp_path / f"verified-{index}")["tree_sha256"] == entry["manifest_sha256"]
    overview = client.get("/api/dashboard").json()
    validate(overview, "dashboard")
    assert overview["totals"]["exports"] == 5 and overview["recent_exports"] == library
    cards = client.get("/api/dashboard?view=cards").json()["recent_campaigns"]
    assert [c["display_name"] for c in cards] == ["Next", "Archive"]
    assert [cell["job_id"] for c in cards for cell in c["cells"] if cell["job_id"]] == [job_id]
    oldest = library[-1]
    assert oldest["export_id"] == exports[0]
    (store.root / "exports" / f"{oldest['export_id']}.zip").unlink()
    assert client.get(oldest["download_url"]).status_code == 404
    assert not store.rows("SELECT * FROM calls")


def test_cards_match_full_views_without_loading_games_or_ledgers(setup_client):
    client, store, _ = setup_client
    saved = save(client, prepare(client)).json()
    path = f"/api/campaigns/{saved['campaign_id']}"
    frozen = client.get("/api/campaigns?view=cards").json()
    assert frozen["campaigns"][0]["readiness"] == saved["readiness"]
    assert frozen["preflight"]["passed"]
    # Retrying Start in the compact UI must preserve the same queued jobs and previews.
    started = client.post(path + "/run").raise_for_status().json()
    repeated = client.post(path + "/run?view=cards").raise_for_status().json()
    assert started["status"] == repeated["status"] == "running"
    games = [cell["game"] for cell in started["cells"]]
    assert [cell["job_id"] for cell in repeated["cells"]] == [game["job_id"] for game in games]
    assert len({g["job_id"] for g in games}) == len(store.rows("SELECT job_id FROM jobs")) == 4
    for game in games:
        assert game["status"] == "queued" and game["allowed_actions"] == ["pause", "cancel"]
        assert game["snapshot_kind"] == "initial_preview" and len(game["snapshot"]["board"]) == 40
        assert len(game["snapshot"]["players"]) == 4
    assert not store.rows("SELECT 1 FROM commits") and not store.rows("SELECT 1 FROM calls")
    job = games[0]
    journal = Journal(store, job["job_id"], store.claim(job["job_id"]))
    with journal.transition("advance", snapshot={**job["snapshot"], "turn_index": 23}):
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
        assert card["game"]["snapshot"]["run_id"] == card["run_id"]
        assert card["allowed_actions"] == original["allowed_actions"]
        assert card["models_by_seat"] == original["models_by_seat"]
