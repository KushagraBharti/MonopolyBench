from fastapi.testclient import TestClient
import pytest

from monopoly_api.jobs_api import create_cloud_app


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    monkeypatch.setenv("MB_DASHBOARD_PASSWORD", "password")
    monkeypatch.setenv("MB_SESSION_SECRET", "s" * 64)
    monkeypatch.setenv("MB_EXPORT_TOKEN", "export-secret")
    app = create_cloud_app(tmp_path)
    with TestClient(app, base_url="https://testserver") as client:
        yield client, app.state.store


def test_cloud_auth_token_scope_csrf_and_legacy_controls(cloud):
    client, _ = cloud
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/jobs").status_code == 401
    export = {"Authorization": "Bearer export-secret"}
    assert client.get("/api/exports", headers=export).status_code == 200
    assert client.get("/api/jobs", headers=export).status_code == 401
    assert client.post("/api/resume-all", headers=export).status_code == 401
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
    client, _ = cloud
    for _ in range(10):
        assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401
    assert client.post("/api/auth/login", json={"password": "password"}).status_code == 429


def test_only_versioned_public_bundles_are_reusable(cloud, tmp_path, monkeypatch):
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


def test_smoke_preparation_is_immutable_and_launch_idempotent(cloud, monkeypatch, tmp_path):
    import json
    path = tmp_path / "build.json"
    path.write_text(json.dumps({"git_sha": "test", "image_digest": "test"}))
    monkeypatch.setenv("MB_BUILD_INFO", str(path))
    client, store = cloud
    client.post("/api/auth/login", json={"password": "password"})
    assert client.post("/api/smoke/prepare", json={"max_turns": 50}).status_code == 422
    prepared = client.post("/api/smoke/prepare", json={"count": 2}).json()
    payload = {"preparation_id": prepared["preparation_id"], "idempotency_key": "test-key-123"}
    first = client.post("/api/smoke", json=payload)
    second = client.post("/api/smoke", json=payload)
    assert first.status_code == second.status_code == 200
    assert [j["job_id"] for j in first.json()] == [j["job_id"] for j in second.json()]
    assert len(store.rows("SELECT * FROM jobs")) == 2
    job_id = first.json()[0]["job_id"]
    assert client.post(f"/api/jobs/{job_id}/resume").status_code == 409
    assert client.get(f"/api/jobs/{job_id}/artifacts?path=../ledger.sqlite").status_code == 409


@pytest.mark.parametrize("kind", ["games", "smoke"])
def test_review_and_retry_after_interrupted_launch(setup_client, monkeypatch, kind):
    from test_cloud_dashboard import validate
    client, store, _ = setup_client
    monkeypatch.setenv("MB_DEMO", "1")
    path = "/api/" + kind
    monkeypatch.delenv("MB_TEST_MODE", raising=False)
    assert not client.post(path + "/prepare?summary=true", json={}).json()["demo"]
    monkeypatch.setenv("MB_TEST_MODE", "1")
    assert client.get("/api/dashboard?view=cards").json()["status"]["demo"]
    review = client.post(path + "/prepare?summary=true", json={"count": 2} if kind == "smoke" else {}).json()
    validate(review, "gameReview")
    assert review["demo"] and not store.rows("SELECT * FROM jobs")
    prepared = store.state("prepare:" + review["preparation_id"])
    assert prepared["configs"] == review["configs"] and prepared["preflight"]["passed"]
    body = {"preparation_id": review["preparation_id"], "idempotency_key": "retry-launch"}
    # Interrupt the actual launch after one durable write but before its reply.
    create = store.create_job

    def interrupt(*args, **kwargs):
        create(*args, **kwargs)
        raise TimeoutError("lost response")

    with monkeypatch.context() as failure:
        failure.setattr(store, "create_job", interrupt)
        with pytest.raises(TimeoutError, match="lost response"):
            client.post(path + "?summary=true", json=body)
    first, = store.rows("SELECT job_id FROM jobs")
    links = client.post(path + "?summary=true", json=body).json()
    validate(links, "gameLinks")
    assert links[0]["job_id"] == first["job_id"]
    full = client.post(path, json=body).json()
    assert links == [{"job_id": job["job_id"]} for job in full]
    assert len(store.rows("SELECT * FROM jobs")) == len(links) == len(review["configs"])


def test_live_committed_snapshot_batch_and_export_range(cloud, monkeypatch, tmp_path):
    import json
    from monopoly_arena.cloud_campaign import run_config
    from monopoly_arena.journal import Journal
    from starlette.websockets import WebSocketDisconnect
    client, store = cloud
    path = tmp_path / "build.json"
    path.write_text(json.dumps({"git_sha": "test", "image_digest": "test"}))
    monkeypatch.setenv("MB_BUILD_INFO", str(path))
    job = store.create_job(run_config(42, "live-test", max_turns=5), kind="smoke", key="live-test")
    job_id = job["job_id"]
    execution = store.claim(job_id)
    journal = Journal(store, job_id, execution)
    snapshot = {"run_id": "live-test", "turn_index": 2, "phase": "START_TURN"}
    with journal.transition("advance", snapshot=snapshot):
        journal.write(store.root / "runs/live-test/events.jsonl", b'{"seq":1}\n{"seq":2}\n', append=True)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/api/jobs/{job_id}/ws"):
            pass
    client.post("/api/auth/login", json={"password": "password"})
    with client.websocket_connect(f"wss://testserver/api/jobs/{job_id}/ws") as socket:
        assert socket.receive_json()["type"] == "HELLO"
        message = socket.receive_json()
        assert message["snapshot"] == snapshot
        assert message["events"] == [{"seq": 1}, {"seq": 2}]
        assert message["commit_seq"] == 1 and message["reset"]
    store.execute("UPDATE jobs SET status='recovering' WHERE job_id=?", (job_id,))
    recovered = Journal(store, job_id, store.claim(job_id))
    recovered.recover()
    with recovered.transition("advance", snapshot={**snapshot, "turn_index": 3}):
        recovered.write(store.root / "runs/live-test/events.jsonl", b'{"seq":3}\n', append=True)
    with client.websocket_connect(f"wss://testserver/api/jobs/{job_id}/ws?after=1&generation=0") as socket:
        assert socket.receive_json()["type"] == "HELLO"
        message = socket.receive_json()
        assert message["events"] == [{"seq": 3}]
        assert message["commit_seq"] == 2 and message["reset"]
        assert message["snapshot"]["turn_index"] == 3
    package = tmp_path / "package.zip"
    package.write_bytes(bytes(range(100)))
    store.execute("INSERT INTO exports VALUES(?,?,?,?,?,?,?,?,?)", ("export-test", "job", job_id, 1, "completed", str(package), 100, "hash", 0))
    response = client.get("/api/exports/export-test/download", headers={"Range": "bytes=10-19"})
    assert response.status_code == 206 and response.content == bytes(range(10, 20))


def test_live_tail_opens_at_one_committed_boundary_then_streams_normally(setup_client):
    import json
    from monopoly_arena.cloud_campaign import run_config
    from monopoly_arena.journal import Journal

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

    with client.websocket_connect(url + "?tail=500") as socket:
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
    with client.websocket_connect(url + "?tail=1&after=1&generation=0") as socket:
        assert socket.receive_json()["type"] == "HELLO"
        for commit in (2, 3, 4):
            assert socket.receive_json()["commit_seq"] == commit


def test_decision_pages_and_artifacts_only_expose_committed_bytes(cloud, monkeypatch, tmp_path):
    import json
    from monopoly_arena.cloud_campaign import run_config
    from monopoly_arena.journal import Journal, JournalRunFiles
    client, store = cloud
    path = tmp_path / "build.json"
    path.write_text(json.dumps({"git_sha": "test", "image_digest": "test"}))
    monkeypatch.setenv("MB_BUILD_INFO", str(path))
    job = store.create_job(run_config(42, "paged", max_turns=5), kind="smoke", key="paged")
    journal = Journal(store, job["job_id"], store.claim(job["job_id"]))
    files = JournalRunFiles.create(journal, job["run_id"])
    with journal.transition("decisions"):
        for i in range(301):
            for phase in ("decision_started", "decision_resolved"):
                files.write_decision({"decision_id": f"d{i}", "phase": phase, "player_id": "p1", "turn_index": i})
        journal.write(files.prompts_dir / "decision_d300_system.txt", b"committed prompt")
    committed = files.decisions_path.read_bytes()
    with files.decisions_path.open("ab") as handle:
        handle.write(b'{"decision_id":"unpublished","phase":"decision_started"}\n')
    (files.prompts_dir / "decision_unpublished_system.txt").write_text("unpublished prompt")
    client.post("/api/auth/login", json={"password": "password"})
    base = f"/api/jobs/{job['job_id']}"
    assert len(client.get(base + "/decisions").json()) == 50
    final = client.get(base + "/decisions?cursor=300").json()
    assert len(final) == 1 and final[0]["decision_id"] == "d300"
    bundle = client.get(base + "/decisions/d300").json()
    assert bundle["attempts"][0]["system_prompt"] == "committed prompt"
    assert client.get(base + "/decisions/unpublished").status_code == 404
    assert client.get(base + "/artifacts?path=decisions.jsonl").content == committed
    prompt = files.prompts_dir / "decision_d300_system.txt"
    assert client.get(base + "/artifacts?path=prompts/" + prompt.name).content == b"committed prompt"
    prompt.write_bytes(b"unpublished data")
    assert client.get(base + "/decisions/d300").status_code == 409
    assert client.get(base + "/artifacts?path=prompts/" + prompt.name).status_code == 409
    files.decisions_path.write_bytes(committed[:-1])
    assert client.get(base + "/artifacts?path=decisions.jsonl").status_code == 409


def test_shared_tailer_disconnects_only_slow_viewer(cloud):
    import asyncio
    from monopoly_api.live import LiveHub
    _, store = cloud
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


def test_cancelled_websocket_releases_shared_tailer(cloud):
    import asyncio
    import anyio
    from monopoly_api.auth import Auth, COOKIE
    from monopoly_api.live import LiveHub, live

    _, store = cloud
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

        class Store:
            def job(self, job_id):
                return {"job_id": job_id, "run_id": job_id}
            def rows(self, *args):
                return store.rows(*args)

        with scope:
            await live(Socket(), "cancelled-viewer", Store(), auth, hub)
        assert not hub.tailers
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    asyncio.run(check())


def test_decision_cache_tails_new_commits_without_rescanning_journal(cloud, monkeypatch, tmp_path):
    import json
    from pathlib import Path
    from monopoly_arena.cloud_campaign import run_config
    from monopoly_arena.journal import Journal, JournalRunFiles
    from monopoly_api.cloud_readers import CloudReaders
    _, store = cloud
    identity = tmp_path / "build.json"
    identity.write_text(json.dumps({"git_sha": "test", "image_digest": "test"}))
    monkeypatch.setenv("MB_BUILD_INFO", str(identity))
    job = store.create_job(run_config(42, "indexed", max_turns=5), kind="smoke", key="indexed")
    journal = Journal(store, job["job_id"], store.claim(job["job_id"]))
    files = JournalRunFiles.create(journal, job["run_id"])
    with journal.transition("decision"):
        files.write_decision({"decision_id": "first", "phase": "decision_started"})
        journal.write(files.prompts_dir / "decision_first_system.txt", b"x" * 100_000)
    first_end = journal.path.stat().st_size
    positions = []
    original_open = Path.open
    class TrackedReader:
        def __init__(self, handle):
            self.handle = handle
        def __getattr__(self, name):
            return getattr(self.handle, name)
        def seek(self, offset):
            positions.append(offset)
            return self.handle.seek(offset)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.handle.close()
    def opened(path, mode="r", *args, **kwargs):
        handle = original_open(path, mode, *args, **kwargs)
        return TrackedReader(handle) if path == journal.path and mode == "rb" else handle
    monkeypatch.setattr(Path, "open", opened)
    readers = CloudReaders(store)
    assert readers.decisions(job, 0)[0]["decision_id"] == "first"
    assert positions == []  # Published byte limits suffice to render a decision page.
    assert readers.bundle(job, "first")["attempts"][0]["system_prompt"] == "x" * 100_000
    readers.artifacts(job)
    assert positions == [0]
    files.write_decision({"decision_id": "second", "phase": "decision_started"})
    assert [r["decision_id"] for r in readers.decisions(job, 0)] == ["first", "second"]
    readers.bundle(job, "first")
    assert positions == [0, first_end]


def test_review_summary_read_keeps_a_journaled_run_recoverable(tmp_path, monkeypatch):
    from monopoly_api.run_manager import RunManager
    from monopoly_arena.cloud_campaign import run_config
    from monopoly_arena.job_store import JobStore
    from monopoly_arena.journal import Journal, JournalRunFiles
    store = JobStore(tmp_path / "data")
    job = store.create_job(run_config(7, "reviewed-live", max_turns=5), kind="smoke", key="reviewed-live")
    execution = store.claim(job["job_id"])
    journal = Journal(store, job["job_id"], execution)
    files = JournalRunFiles.create(journal, job["run_id"])
    with journal.transition("advance"):
        files.write_event({"seq": 0, "turn_index": 0, "type": "GAME_STARTED", "run_id": job["run_id"]})
    manager = RunManager(store.root / "runs", runner_factory=lambda **_: None, openrouter_factory=lambda: object())
    assert manager.saved.reviews(job["run_id"], "summary") is not None
    assert not files.review_summary_path.exists()
    Journal(store, job["job_id"], execution).recover()  # No unjournaled canonical file.
