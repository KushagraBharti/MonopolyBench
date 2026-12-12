from __future__ import annotations

import asyncio
from contextlib import ExitStack
import json
from typing import Any
from urllib.parse import urlparse

from fastapi import WebSocket

from monopoly_arena.job_store import JobStore
from monopoly_telemetry.writer_jsonl import decode_json
from .auth import Auth, COOKIE
from .job_views import committed_snapshot
from .ws_protocol import stream_until_disconnect


def _event_end(commit: dict[str, Any], name: str) -> tuple[int, int]:
    end = json.loads(commit["offsets_json"]).get(name, {}).get("bytes", 0)
    last = commit["last_event_seq"]
    if type(end) is not int or end < 0 or type(last) is not int or last < -1 or (end == 0) != (last == -1):
        raise ValueError("Invalid committed event boundary")
    return end, last


def _events(data: bytes, run_id: str, first: int, last: int, *, tail: int | None = None) -> list[dict[str, Any]]:
    if data and not data.endswith(b"\n"):
        raise ValueError("Incomplete committed event record")
    lines = data.splitlines()
    if tail is not None:
        lines = lines[-tail:]
    if len(lines) != last - first + 1:
        raise ValueError("Committed event count differs from the ledger")
    events = []
    for index, line in enumerate(lines, first):
        event = decode_json(line)
        if not isinstance(event, dict) or event.get("run_id", run_id) != run_id:
            raise ValueError("Invalid event in committed run")
        seq = event.get("seq", event.get("event_seq"))
        if type(seq) is not int or seq != index:
            raise ValueError("Committed event sequence has a gap")
        events.append(event)
    return events


def _snapshot(store: JobStore, run_id: str, commit: dict[str, Any]) -> dict[str, Any] | None:
    if not commit["snapshot_path"]:
        return None
    snapshot = committed_snapshot(store, run_id, commit["snapshot_path"], commit.get("snapshot_sha256"))
    if snapshot is None:
        raise ValueError("Invalid committed snapshot")
    return snapshot


def _batch(job: dict[str, Any], commit: dict[str, Any], snapshot: dict[str, Any] | None,
           events: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema_version": "v2", "job_id": job["job_id"], "run_id": job["run_id"],
        "commit_seq": commit["commit_seq"], "recovery_generation": commit["recovery_generation"],
        "last_event_seq": commit["last_event_seq"], "snapshot": snapshot, "events": events,
    }


def _initial_view(store: JobStore, job: dict[str, Any], cutoff: int, limit: int) -> dict[str, Any]:
    """One board and event window at the subscription boundary, even if the writer has advanced."""
    rows = store.rows("SELECT * FROM commits WHERE job_id=? AND commit_seq=?", (job["job_id"], cutoff))
    if not rows:
        raise RuntimeError("Committed backfill has a gap")
    commit = rows[0]
    name = f"runs/{job['run_id']}/events.jsonl"
    end, last = _event_end(commit, name)
    snapshot = _snapshot(store, job["run_id"], commit)
    if not end:
        return _batch(job, commit, snapshot, [])

    # Read backwards from the committed byte count, never physical EOF. Find one
    # extra newline so the first retained record is whole before decoding UTF-8.
    chunks = []
    newlines = 0
    with (store.root / name).open("rb") as handle:
        while end and newlines <= limit:
            start = max(0, end - 64 * 1024)
            handle.seek(start)
            chunk = handle.read(end - start)
            if len(chunk) != end - start:
                raise ValueError("Incomplete committed event stream")
            chunks.append(chunk)
            newlines += chunk.count(b"\n")
            end = start
    events = _events(b"".join(reversed(chunks)), job["run_id"], max(0, last + 1 - limit), last, tail=limit)
    return _batch(job, commit, snapshot, events)


def committed_batches(store: JobStore, job: dict[str, Any], cursor: int, through: int | None = None) -> list[dict[str, Any]]:
    rows = store.rows("SELECT * FROM commits WHERE job_id=? AND commit_seq>? AND (? IS NULL OR commit_seq<=?) ORDER BY commit_seq LIMIT 50", (job["job_id"], cursor, through, through))
    if not rows:
        return []
    name = f"runs/{job['run_id']}/events.jsonl"
    start, last = 0, -1
    if cursor:
        prior = store.rows("SELECT offsets_json,last_event_seq FROM commits WHERE job_id=? AND commit_seq=?",
                           (job["job_id"], cursor))
        if not prior:
            raise ValueError("Missing reconnect boundary")
        start, last = _event_end(prior[0], name)
    batches = []
    # Scan one bounded page forward. Artifact-only commits reuse the previous
    # checkpoint and must leave both event boundaries unchanged.
    with ExitStack() as page:
        stream = snapshot = previous = None
        for seq, commit in enumerate(rows, cursor + 1):
            end, final = _event_end(commit, name)
            if commit["commit_seq"] != seq or end < start:
                raise ValueError("Committed backfill has a gap")
            data = b""
            if end > start:
                if stream is None:
                    stream = page.enter_context((store.root / name).open("rb"))
                    stream.seek(start)
                data = stream.read(end - start)
                if len(data) != end - start:
                    raise ValueError("Incomplete committed event stream")
            events = _events(data, job["run_id"], last + 1, final)
            key = commit["snapshot_path"], commit.get("snapshot_sha256")
            if key != previous:
                snapshot = _snapshot(store, job["run_id"], commit)
                previous = key
            batches.append(_batch(job, commit, snapshot, events))
            start, last = end, final
    return batches


class GameTailer:
    def __init__(self, store: JobStore, job: dict[str, Any]):
        self.store, self.job = store, job
        last = store.rows("SELECT MAX(commit_seq) AS seq FROM commits WHERE job_id=?", (job["job_id"],))
        self.cursor = last[0]["seq"] or 0
        self.viewers: set[asyncio.Queue] = set()
        self.task: asyncio.Task | None = None

    def publish(self, batch: dict[str, Any] | None) -> None:
        for queue in tuple(self.viewers):
            if queue.full():
                # Disconnect lagging viewers; each can backfill from its last
                # commit without holding up the tailer or game workers.
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)
                self.viewers.remove(queue)
            else:
                queue.put_nowait(batch)

    async def run(self) -> None:
        try:
            while self.viewers:
                batches = await asyncio.to_thread(committed_batches, self.store, self.job, self.cursor)
                for batch in batches:
                    self.cursor = batch["commit_seq"]
                    self.publish(batch)
                    await asyncio.sleep(0)
                await asyncio.sleep(0 if batches else 0.5)
        except Exception:
            self.publish(None)


class LiveHub:
    """One tailer per viewed game; bounded, independent viewer queues."""
    def __init__(self, store: JobStore):
        self.store = store
        self.tailers: dict[str, GameTailer] = {}

    def subscribe(self, job: dict[str, Any]) -> tuple[GameTailer, asyncio.Queue, int]:
        tailer = self.tailers.get(job["job_id"])
        if tailer is None or tailer.task is None or tailer.task.done():
            tailer = GameTailer(self.store, job)
            self.tailers[job["job_id"]] = tailer
        queue: asyncio.Queue = asyncio.Queue(maxsize=32)
        tailer.viewers.add(queue)
        if tailer.task is None:
            tailer.task = asyncio.create_task(tailer.run())
        return tailer, queue, tailer.cursor

    async def unsubscribe(self, tailer: GameTailer, queue: asyncio.Queue) -> None:
        tailer.viewers.discard(queue)
        if not tailer.viewers:
            if self.tailers.get(tailer.job["job_id"]) is tailer:
                del self.tailers[tailer.job["job_id"]]
            if tailer.task:
                tailer.task.cancel()
                await asyncio.gather(tailer.task, return_exceptions=True)


async def live(websocket: WebSocket, job_id: str, store: JobStore, auth: Auth, hub: LiveHub) -> None:
    origin = websocket.headers.get("origin")
    if not auth.valid(websocket.cookies.get(COOKIE)) or origin and urlparse(origin).netloc != websocket.headers.get("host"):
        await websocket.close(code=4401)
        return
    try:
        job = store.job(job_id)
        cursor = max(0, int(websocket.query_params.get("after", "0")))
        generation = int(websocket.query_params.get("generation", "-1"))
        tail = min(500, int(websocket.query_params.get("tail", "0")))
    except (KeyError, ValueError):
        await websocket.close(code=4404)
        return
    await websocket.accept()
    tailer, queue, cutoff = hub.subscribe(job)
    if cursor > cutoff:
        cursor, generation = 0, -1
    changes_only = websocket.query_params.get("snapshots") == "changes"
    previous_board: dict[str, Any] | None = None

    async def send(batch: dict[str, Any]) -> None:
        nonlocal cursor, generation, previous_board
        reset = generation != batch["recovery_generation"]
        # The first board on each connection and every recovery reset stand
        # alone. Never change the batch shared with other viewers.
        message = {**batch, "type": "SNAPSHOT" if reset else "EVENT", "reset": reset}
        if changes_only and not reset and batch["snapshot"] == previous_board:
            message["snapshot"] = None
        await asyncio.wait_for(websocket.send_json(message), 5)
        previous_board = batch["snapshot"]
        cursor, generation = batch["commit_seq"], batch["recovery_generation"]

    async def stream() -> None:
        await asyncio.wait_for(websocket.send_json({"type": "HELLO", "schema_version": "v2", "job_id": job_id, "run_id": job["run_id"]}), 5)
        # Subscribe before backfilling a fixed boundary so concurrent commits
        # cannot fall between historical reads and live delivery.
        if tail > 0 and not cursor and generation == -1 and cutoff:
            await send(await asyncio.to_thread(_initial_view, store, job, cutoff, tail))
        while cursor < cutoff:
            batches = await asyncio.to_thread(committed_batches, store, job, cursor, cutoff)
            if not batches:
                raise RuntimeError("Committed backfill has a gap")
            for batch in batches:
                await send(batch)
        while True:
            batch = await queue.get()
            if batch is None:
                await websocket.close(code=1013)
                return
            if batch["commit_seq"] > cursor:
                await send(batch)

    await stream_until_disconnect(websocket, asyncio.create_task(stream()), lambda: hub.unsubscribe(tailer, queue))
