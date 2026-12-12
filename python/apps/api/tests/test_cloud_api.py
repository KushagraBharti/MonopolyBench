"""Cloud review, launch, spectator and evidence boundaries with a disposable ledger."""
import asyncio
import json
import sqlite3
from pathlib import Path

import anyio
from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from monopoly_api.auth import Auth, COOKIE
from monopoly_api.jobs_api import create_cloud_app
from monopoly_api.live import LiveHub, live
from monopoly_arena import worker
from monopoly_arena.cloud_campaign import run_config
from monopoly_arena.execution_policy import MODELS, OperationalPause
from monopoly_arena.finalizer import finalize
from monopoly_arena.job_store import JobStore
from monopoly_arena.journal import Journal, JournalRunFiles
from monopoly_engine import Engine

from test_campaign_setup import validate


@pytest.fixture
def credentials(monkeypatch):
    monkeypatch.setenv("MB_DASHBOARD_PASSWORD", "password")
    monkeypatch.setenv("MB_SESSION_SECRET", "s" * 64)
    monkeypatch.setenv("MB_EXPORT_TOKEN", "export-secret")


@pytest.fixture
def cloud(tmp_path, credentials):
    with TestClient(create_cloud_app(tmp_path), base_url="https://testserver") as client:
        yield client


def test_cloud_auth_token_scope_csrf_and_legacy_controls(cloud):
    client = cloud
    assert client.get("/api/health").status_code == 200
    export = {"Authorization": "Bearer export-secret"}
    assert client.get("/api/exports", headers=export).status_code == 200
    for path in ("/api/jobs", "/api/dashboard"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=export).status_code == 401
    assert client.post("/api/resume-all", headers=export).status_code == 401
    assert client.post("/api/campaigns/prepare", headers=export, json={"name": "No session"}).status_code == 401
    response = client.post("/api/auth/login", json={"password": "password"})
    assert response.status_code == 200
    assert "Secure" in response.headers["set-cookie"]
    assert "HttpOnly" in response.headers["set-cookie"]
    assert client.get("/api/jobs").status_code == 200
    assert client.post("/api/resume-all", headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post("/run/start", json={}).status_code in {404, 405}
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/jobs").status_code == 401


def test_login_rate_limit(cloud):
    for _ in range(10):
        assert cloud.post("/api/auth/login", json={"password": "wrong"}).status_code == 401
    assert cloud.post("/api/auth/login", json={"password": "password"}).status_code == 429


def test_only_versioned_public_bundles_are_reusable(credentials, tmp_path, monkeypatch):
    from monopoly_api import jobs_api
    assets = tmp_path / "frontend/dist/assets"
    assets.mkdir(parents=True)
    source = b"/* static */" * 1000
    (assets / "index-B5vTMDc5.js").write_bytes(source)
    (assets / "index.js").write_bytes(source)
    (assets.parent / "index.html").write_text("app")
    image = assets.parent / "logo2.png"
    image.write_bytes(b"first logo")
    monkeypatch.setattr(jobs_api, "resolve_repo_root", lambda: tmp_path)
    with TestClient(create_cloud_app(tmp_path), base_url="https://testserver") as client:
        bundle = client.get("/assets/index-B5vTMDc5.js", headers={"Accept-Encoding": "gzip"})
        assert bundle.content == source and bundle.headers["content-encoding"] == "gzip"
        assert "immutable" in bundle.headers["cache-control"]
        assert client.get("/assets/index.js").headers["cache-control"] == "no-store"
        assert client.get("/assets/missing-B5vTMDc5.js").headers["cache-control"] == "no-store"
        assert client.get("/logo2.png", follow_redirects=False).status_code == 303
        client.post("/api/auth/login", json={"password": "password"})
        first = client.get("/logo2.png")
        assert first.headers["cache-control"] == "private, no-cache"
        check = {"If-None-Match": first.headers["etag"]}
        assert client.get("/logo2.png", headers=check).status_code == 304
        image.write_bytes(b"replacement logo")
        assert client.get("/logo2.png", headers=check).content == b"replacement logo"
        for path in ("/", "/api/dashboard?view=cards"):
            assert client.get(path).headers["cache-control"] == "no-store"


@pytest.mark.parametrize("change", ["demo_to_live", "live_to_demo", "legacy", "build", "demo_without_test_mode"])
def test_review_blocks_launch_after_runtime_change(setup_client, monkeypatch, change):
    client, store, identity = setup_client
    monkeypatch.setenv("MB_DEMO", "1" if change in {"demo_to_live", "demo_without_test_mode"} else "0")
    monkeypatch.setenv("MB_TEST_MODE", "1" if change == "demo_to_live" else "0")
    review = client.post("/api/games/prepare?summary=true", json={}).json()
    assert review["demo"] == (change == "demo_to_live")
    if change == "build":
        identity.write_text('{"git_sha": "different", "image_digest": "different"}')
    elif change == "legacy":
        key = "prepare:" + review["preparation_id"]
        prior = store.state(key)
        prior["configs"][0].pop("provider_mode", None)
        store.set_state(key, prior)
    elif change in {"demo_to_live", "live_to_demo"}:
        for name in ("MB_DEMO", "MB_TEST_MODE"):
            monkeypatch.setenv(name, "0" if review["demo"] else "1")
    body = {"preparation_id": review["preparation_id"], "idempotency_key": "reviewed"}
    assert client.post("/api/games?summary=true", json=body).status_code == 409
    assert not store.rows("SELECT * FROM jobs")


def test_worker_checks_demo_mode_again_before_any_provider_access(setup_client, monkeypatch):
    client, store, _ = setup_client
    monkeypatch.setenv("MB_DEMO", "1")
    monkeypatch.setenv("MB_TEST_MODE", "1")
    review = client.post("/api/smoke/prepare?summary=true", json={}).json()
    body = {"preparation_id": review["preparation_id"], "idempotency_key": "demo-launch"}
    job, = client.post("/api/smoke?summary=true", json=body).raise_for_status().json()
    job_id = job["job_id"]
    monkeypatch.delenv("MB_DEMO")
    monkeypatch.delenv("MB_TEST_MODE")
    monkeypatch.setattr(worker, "CloudClient", lambda *_: pytest.fail("Attempted provider access"))
    with pytest.raises(OperationalPause) as pause:
        asyncio.run(worker.play(store, job_id, store.claim(job_id)))
    assert pause.value.reason == "provider_mode"
    store.pause(job_id, pause.value.reason, str(pause.value))
    resume = f"/api/jobs/{job_id}/resume"
    assert client.post(resume).status_code == 409
    skipped, = client.post("/api/resume-all").json()["skipped"]
    assert skipped["job_id"] == job_id and store.job(job_id)["status"] == "paused"
    monkeypatch.setenv("MB_DEMO", "1")
    monkeypatch.setenv("MB_TEST_MODE", "1")
    assert client.post(resume).json()["status"] == "recovering"
    assert not store.rows("SELECT * FROM calls")


@pytest.mark.parametrize("kind", ["games", "smoke"])
def test_review_and_retry_after_interrupted_launch(setup_client, monkeypatch, kind):
    client, store, _ = setup_client
    monkeypatch.setenv("MB_DEMO", "1")
    path = "/api/" + kind
    monkeypatch.setenv("MB_TEST_MODE", "1")
    assert client.get("/api/dashboard?view=cards").json()["status"]["demo"]
    seats = [MODELS[3], MODELS[1], MODELS[3], MODELS[0]]
    settings = {"models": seats, "cost_budget": 2.5, "max_turns": None, "effort": "high"}
    if kind == "smoke":
        settings.update(count=2, max_turns=10, effort="low")
    review = client.post(path + "/prepare?summary=true", json=settings).raise_for_status().json()
    validate(review, "gameReview")
    assert review["demo"] and not store.rows("SELECT * FROM jobs")
    prepared = store.state("prepare:" + review["preparation_id"])
    assert prepared["configs"] == review["configs"] and prepared["preflight"]["passed"]
    body = {"preparation_id": review["preparation_id"], "idempotency_key": "retry-launch"}
    other_path = "/api/games" if kind == "smoke" else "/api/smoke"
    assert client.post(other_path, json=body).status_code == 409
    if kind == "smoke":
        # Fail the second insert inside SQLite. No part of the launch may
        # become runnable or reserve its receipt independently.
        store.execute("""CREATE TRIGGER interrupted BEFORE INSERT ON jobs WHEN EXISTS(SELECT 1 FROM jobs)
                         BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
            client.post(path, json=body)
        store.execute("DROP TRIGGER interrupted")
        assert not store.rows("SELECT * FROM jobs") and store.state("launch:retry-launch") is None

    def interrupt(response):
        response.raise_for_status()
        raise TimeoutError("lost response")

    with monkeypatch.context() as failure:
        failure.setitem(client.event_hooks, "response", [interrupt])
        with pytest.raises(TimeoutError, match="lost response"):
            client.post(path + "?summary=true", json=body)
    committed = store.rows("SELECT job_id FROM jobs ORDER BY rowid")
    assert len(committed) == len(review["configs"])
    other_settings = {"max_turns": 10_000} if kind == "games" else {}
    other = client.post(path + "/prepare?summary=true", json=other_settings).raise_for_status().json()
    if other_settings:
        assert other["configs"][0]["max_turns"] == 10_000
    assert client.post(path, json={**body, "preparation_id": other["preparation_id"]}).status_code == 409
    links = client.post(path + "?summary=true", json=body).json()
    validate(links, "gameLinks")
    assert links == committed
    full = client.post(path, json=body).json()
    assert links == [{"job_id": job["job_id"]} for job in full]
    assert [job["config"] for job in full] == review["configs"]
    assert len(store.rows("SELECT * FROM jobs")) == len(links) == (2 if kind == "smoke" else 1)
    for job in full:
        assert job["kind"] == ("smoke" if kind == "smoke" else "single") and job["campaign_id"] is None
        config = job["config"]
        assert config["max_turns"] == settings["max_turns"] and config["cost_budget"] == settings["cost_budget"]
        assert [p["openrouter_model_id"] for p in config["players"]] == seats
        assert all(p["reasoning"]["effort"] == settings["effort"] for p in config["players"])
    assert not store.rows("SELECT * FROM calls")


def test_live_board_reconnects_after_worker_recovery(setup_client, monkeypatch):
    client, store, _ = setup_client
    # Leave a pending decision at the first commit, even under the one-turn limit.
    monkeypatch.setattr("monopoly_api.jobs_api.secrets.randbits", lambda bits: 123)
    review = client.post("/api/games/prepare", json={"max_turns": 1}).json()
    body = {"preparation_id": review["preparation_id"], "idempotency_key": "live-board"}
    job, = client.post("/api/games", json=body).json()
    job_id, config = job["job_id"], job["config"]
    base = f"/api/jobs/{job_id}"
    assert config["max_turns"] == 1 and client.post(base + "/resume").status_code == 409
    engine = Engine(seed=config["seed"], run_id=config["run_id"], players=config["players"], max_turns=1)
    assert job["snapshot_kind"] == "initial_preview" and job["snapshot"] == engine.get_snapshot()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(base + "/ws"):
            pass  # The secure session cookie is absent on ws://.

    # The first worker publishes a complete engine batch. A new execution
    # picks up the same journal while the viewer reconnects at that commit.
    for generation, query in enumerate(("", "?after=1&generation=0")):
        journal = Journal(store, job_id, store.claim(job_id))
        if generation:
            journal.recover()
            engine.request_stop()
        files = JournalRunFiles.create(journal, config["run_id"])
        _, events, _, snapshot = engine.advance_until_decision(max_steps=100)
        with journal.transition("advance", snapshot=snapshot):
            for event in events:
                files.write_event(event)
        with client.websocket_connect(f"wss://testserver{base}/ws{query}") as socket:
            assert socket.receive_json()["type"] == "HELLO"
            message = socket.receive_json()
            assert message["reset"] and message["recovery_generation"] == generation
            assert message["commit_seq"] == generation + 1
            assert events and message["events"] == events
            assert message["snapshot"] == snapshot == engine.get_snapshot()
        if not generation:
            assert client.post(base + "/pause").is_success
            assert client.post(base + "/resume").is_success
    committed = client.get(base).json()
    assert committed["snapshot_kind"] == "committed" and committed["snapshot"] == engine.get_snapshot()
    assert not store.rows("SELECT * FROM calls")


def test_live_tail_opens_at_one_committed_boundary_then_streams_normally(setup_client):
    client, store, _ = setup_client
    job_id = store.create_job(run_config(42, "table", max_turns=5), kind="smoke", key="table")["job_id"]
    journal = Journal(store, job_id, store.claim(job_id))
    url = f"wss://testserver/api/jobs/{job_id}/ws"
    path = store.root / "runs/table/events.jsonl"
    snapshot = {"run_id": "table", "turn_index": 2}
    # Include a record that crosses several read boundaries, with UTF-8 text.
    events = [{"seq": i, "text": "🎲" * 40} for i in range(502)]
    events[250]["text"] *= 1000
    with journal.transition("advance", snapshot={**snapshot, "turn_index": 1}):
        journal.write(path, b"".join((json.dumps(e, ensure_ascii=False) + "\n").encode() for e in events), append=True)
    with journal.transition("advance", snapshot=snapshot):
        journal.write(path, b'{"seq":502}\n', append=True)
    with journal.transition("artifact"):
        journal.write(store.root / "runs/table/note.txt", b"done")

    with client.websocket_connect(url + "?tail=501") as socket:
        assert socket.receive_json()["type"] == "HELLO"
        journal.write(path, b'{"seq":503}\n', append=True)
        initial = socket.receive_json()
        assert initial["type"] == "SNAPSHOT" and initial["reset"]
        assert initial["commit_seq"] == 3 and initial["snapshot"] == snapshot
        assert initial["events"] == events[3:] + [{"seq": 502}]
        delta = socket.receive_json()
        assert delta["type"] == "EVENT" and delta["commit_seq"] == 4
        assert delta["events"] == [{"seq": 503}]

    with path.open("ab") as handle:
        handle.write(b'{"seq":504}\n{"seq":')
    with client.websocket_connect(url + "?tail=1") as socket:
        assert socket.receive_json()["type"] == "HELLO"
        assert socket.receive_json()["events"] == [{"seq": 503}]
    # Legacy viewers still start at the first commit. Resumes never skip a commit.
    with client.websocket_connect(url) as socket:
        assert socket.receive_json()["type"] == "HELLO"
        assert socket.receive_json()["events"] == events
    for options, repeated in (("", snapshot), ("&snapshots=changes", None)):
        with client.websocket_connect(url + "?tail=1&after=1&generation=0" + options) as socket:
            assert socket.receive_json()["type"] == "HELLO"
            resumed = [socket.receive_json() for _ in range(3)]
            assert [m["commit_seq"] for m in resumed] == [2, 3, 4]
            assert [m["events"] for m in resumed] == [[{"seq": 502}], [], [{"seq": 503}]]
            assert [m["snapshot"] for m in resumed] == [snapshot, repeated, repeated]

    # Polling must not promote a different board while the stream retries.
    checkpoint = store.root / journal.last()["snapshot_path"]
    raw = checkpoint.read_bytes()
    for damaged in (raw.replace(b'"turn_index":2', b'"turn_index":9'), None):
        if damaged is None:
            checkpoint.unlink()
        else:
            checkpoint.write_bytes(damaged)
        with client.websocket_connect(url + "?tail=1") as socket:
            assert socket.receive_json()["type"] == "HELLO"
            with pytest.raises(WebSocketDisconnect) as closed:
                socket.receive_json()
            assert closed.value.code == 1013
        detail = client.get(f"/api/jobs/{job_id}").json()
        assert detail["snapshot"] is None and detail["snapshot_kind"] == "committed"
        assert client.get("/api/dashboard?view=cards").json()["recent_jobs"][0]["turn_index"] is None
    checkpoint.write_bytes(raw)
    assert client.get(f"/api/jobs/{job_id}").json()["snapshot"] == snapshot


@pytest.fixture
def journaled(setup_client):
    client, store, _ = setup_client
    job = store.create_job(run_config(42, "history", max_turns=5), kind="smoke", key="history")
    journal = Journal(store, job["job_id"], store.claim(job["job_id"]))
    return client, f"/api/jobs/{job['job_id']}", JournalRunFiles.create(journal, job["run_id"])


def test_reconnect_resumes_at_last_complete_commit_after_event_repair(journaled):
    client, base, files = journaled
    files.write_event({"seq": 0})
    events = [{"seq": i, "run_id": "history"} for i in (1, 2)]
    with files.journal.transition("advance"):
        for event in events:
            files.write_event(event)
    url = "wss://testserver" + base + "/ws"
    resume = "?after=1&generation=0"
    data = files.events_path.read_bytes()
    first, second, _ = data.splitlines(keepends=True)

    def rejected(query):
        with client.websocket_connect(url + query) as socket:
            assert socket.receive_json()["type"] == "HELLO"
            with pytest.raises(WebSocketDisconnect) as closed:
                socket.receive_json()
            assert closed.value.code == 1013

    # No bytes, one valid record, missing LF, duplicate sequence and a mixed run.
    for bad in (first, first + second, data[:-1], data.replace(b'"seq":1', b'"seq":2'),
                data.replace(b'history', b'another')):
        files.events_path.write_bytes(bad)
        rejected(resume)
        rejected("?tail=2")
    files.events_path.write_bytes(data)
    with files.journal.transition("metadata"):
        pass
    with client.websocket_connect(url + resume) as socket:
        assert socket.receive_json()["type"] == "HELLO"
        recovered, unchanged = socket.receive_json(), socket.receive_json()
        assert recovered["events"] == events and recovered["commit_seq"] == 2
        assert unchanged["commit_seq"] == 3 and unchanged["last_event_seq"] == 2 and not unchanged["events"]
    files.journal.store.execute("DELETE FROM commits WHERE job_id=? AND commit_seq=2", (files.journal.job_id,))
    rejected(resume)


def test_decision_pages_and_artifacts_only_expose_committed_bytes(journaled):
    client, base, files = journaled
    with files.journal.transition("decisions"):
        for i in range(301):
            for phase in ("decision_started", "decision_resolved"):
                files.write_decision({"decision_id": f"d{i}", "phase": phase, "player_id": "p1", "turn_index": i})
        files.journal.write(files.prompts_dir / "decision_d300_system.txt", b"committed prompt")
    committed = files.decisions_path.read_bytes()
    with files.decisions_path.open("ab") as handle:
        handle.write(b'{"decision_id":"unpublished","phase":"decision_started"}\n')
    (files.prompts_dir / "decision_unpublished_system.txt").write_text("unpublished prompt")
    page = client.get(base + "/decisions").json()
    assert [entry["decision_id"] for entry in page] == [f"d{i}" for i in range(50)]
    last, = client.get(base + "/decisions?cursor=300").json()
    assert last["decision_id"] == "d300" and last["phase"] == "decision_resolved"
    assert client.get(base + "/decisions/d300").json()["attempts"][0]["system_prompt"] == "committed prompt"
    assert client.get(base + "/decisions/unpublished").status_code == 404
    assert client.get(base + "/artifacts?path=../ledger.sqlite").status_code == 409
    ledger = base + "/artifacts?path=decisions.jsonl"
    assert client.get(ledger).content == committed
    # Even an already indexed page must reject a same-length, valid JSON edit.
    files.decisions_path.write_bytes(committed.replace(b'"d0"', b'"xx"'))
    assert client.get(base + "/decisions").status_code == 409
    assert client.get(ledger).status_code == 409
    files.decisions_path.write_bytes(committed)
    assert client.get(base + "/decisions").json() == page
    assert client.get(ledger).content == committed
    files.decisions_path.write_bytes(committed[:-1])
    assert client.get(ledger).status_code == 409


def test_prompt_changed_or_lost_after_commit_is_unavailable(journaled):
    client, base, files = journaled
    prompt = files.prompts_dir / "decision_d1_system.txt"
    with files.journal.transition("decision"):
        files.write_decision({"decision_id": "d1", "phase": "decision_started"})
        files.journal.write(prompt, b"committed prompt")
    artifact = base + "/artifacts?path=prompts/" + prompt.name
    assert client.get(artifact).content == b"committed prompt"
    for changed in (b"unpublished data", b"committed prompt plus extra"):
        prompt.write_bytes(changed)
        assert client.get(base + "/decisions/d1").status_code == client.get(artifact).status_code == 409
    prompt.unlink()
    assert client.get(base + "/decisions/d1").status_code == client.get(artifact).status_code == 409


def test_diagnostic_export_does_not_publish_interrupted_prompts(journaled):
    client, base, files = journaled
    journal = files.journal
    with journal.transition("decision"):
        files.write_decision({"decision_id": "d1", "phase": "decision_started"})
        journal.write(files.prompts_dir / "decision_d1_system.txt", b"reviewed")
    # The writer left a new attempt on disk but never committed it.
    (files.prompts_dir / "decision_later_system.txt").write_text("unpublished")
    assert client.post(base + "/cancel").json()["status"] == "cancelled"
    asyncio.run(finalize(journal.store, journal.job_id))
    assert client.get(base + "/decisions/d1").json()["attempts"][0]["system_prompt"] == "reviewed"
    assert client.get(base + "/decisions/later").status_code == 404
    assert client.get(base + "/artifacts?path=prompts/decision_later_system.txt").status_code == 404
    assert {entry["path"] for entry in client.get(base + "/artifacts").json()} == {
        "decisions.jsonl", "prompts/decision_d1_system.txt"}


def test_shared_tailer_disconnects_only_slow_viewer(tmp_path):
    store = JobStore(tmp_path)

    async def check():
        hub = LiveHub(store)
        job = {"job_id": "viewed", "run_id": "viewed"}
        first, slow, _ = hub.subscribe(job)
        second, fast, _ = hub.subscribe(job)
        assert first is second
        for i in range(40):
            first.publish({"commit_seq": i})
            assert fast.get_nowait() == {"commit_seq": i}
        assert slow.qsize() == 1 and slow.get_nowait() is None
        assert slow not in first.viewers and fast in first.viewers
        await hub.unsubscribe(first, slow)
        assert hub.tailers["viewed"] is first
        await hub.unsubscribe(second, fast)
        assert not hub.tailers and first.task.done()
    asyncio.run(check())


def test_cancelled_websocket_releases_shared_tailer(journaled):
    _, _, files = journaled
    store = files.journal.store
    auth = Auth()

    async def check():
        hub = LiveHub(store)
        scope = anyio.CancelScope()
        # No commits are needed: cancellation after HELLO must still release
        # the subscription, send/receive tasks, and shared polling task.
        class Socket:
            headers = {}
            cookies = {COOKIE: auth.session()}
            query_params = {}
            async def accept(self):
                pass
            async def send_json(self, value):
                scope.cancel()
            async def receive_text(self):
                await anyio.sleep_forever()
            async def close(self, **kwargs):
                await anyio.sleep(0)

        with scope:
            await live(Socket(), files.journal.job_id, store, auth, hub)
        assert not hub.tailers
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    asyncio.run(check())


def test_decision_cache_tails_new_commits_without_rescanning_journal(journaled, monkeypatch):
    import io

    client, base, files = journaled
    journal = files.journal
    with journal.transition("decision"):
        files.write_decision({"decision_id": "first", "phase": "decision_started"})
        journal.write(files.prompts_dir / "decision_first_system.txt", b"x" * 100_000)

    # Count actual bytes consumed, independent of the sequence of seeks.
    reads = []
    original_open = Path.open

    class CountedJournal(io.FileIO):
        def readinto(self, buffer):
            size = super().readinto(buffer)
            reads.append(size)
            return size

    def opened(path, mode="r", *args, **kwargs):
        if path == journal.path and mode == "rb":
            return io.BufferedReader(CountedJournal(path, mode))
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opened)
    assert client.get(base + "/decisions").json()[0]["decision_id"] == "first"
    assert not reads  # Pages need only the published ledger offsets.
    assert client.get(base + "/decisions/first").json()["attempts"][0]["system_prompt"] == "x" * 100_000
    assert client.get(base + "/artifacts").is_success
    assert sum(reads) == journal.path.stat().st_size
    files.write_decision({"decision_id": "second", "phase": "decision_started"})
    assert [r["decision_id"] for r in client.get(base + "/decisions").json()] == ["first", "second"]
    assert client.get(base + "/decisions/second").json()["summary"]["phase"] == "decision_started"
    assert sum(reads) == journal.path.stat().st_size


def test_review_summary_read_keeps_a_journaled_run_recoverable(journaled):
    from monopoly_api.saved_runs import SavedRuns

    _, _, files = journaled
    journal = files.journal
    files.write_event({"seq": 0, "turn_index": 0, "type": "GAME_STARTED", "run_id": files.run_id})
    assert SavedRuns(journal.root / "runs").reviews(files.run_id, "summary") is not None
    assert not files.review_summary_path.exists()
    journal.recover()
