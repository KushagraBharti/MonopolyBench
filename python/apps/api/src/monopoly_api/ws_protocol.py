"""Viewer delivery. The simulation never waits for a spectator's network."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import json
import time
from typing import Any

import anyio
from fastapi import WebSocket, WebSocketDisconnect


async def stream_until_disconnect(
    socket: WebSocket, sender: asyncio.Task[None], unsubscribe: Callable[[], Awaitable[None]],
) -> None:
    async def disconnected() -> None:
        while True:
            await socket.receive_text()

    reader = asyncio.create_task(disconnected())
    retry = False
    try:
        done, _ = await asyncio.wait((sender, reader), return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if not task.cancelled():
                task.result()
    except WebSocketDisconnect:
        pass
    except (asyncio.TimeoutError, RuntimeError, OSError, ValueError):
        # A failed backfill is retryable from the last delivered commit.
        retry = True
    finally:
        # Disconnect and ASGI cancellation can race. Neither should leak a
        # reader, a backfill task, or the shared tailer for a cloud job.
        with anyio.CancelScope(shield=True):
            retry = retry or sender.cancelled()
            sender.cancel()
            reader.cancel()
            await asyncio.gather(sender, reader, return_exceptions=True)
            await unsubscribe()
            try:
                with anyio.move_on_after(2):
                    await socket.close(code=1013 if retry else 1000)
            except (RuntimeError, WebSocketDisconnect, OSError):
                pass  # The peer may have disconnected first.


def _frame(kind: str, payload: dict[str, Any]) -> str:
    return json.dumps({"type": kind, "payload": payload}, separators=(",", ":"))


class LiveFeed:
    def __init__(self, status: Callable[[], dict[str, Any]]) -> None:
        self._status = status
        self._viewers: dict[asyncio.Queue[str], tuple[asyncio.Task[None], bool]] = {}

    @property
    def count(self) -> int:
        return len(self._viewers)

    def publish(self, kind: str, payload: dict[str, Any]) -> None:
        if not self._viewers:
            return
        frame = _frame(kind, payload)
        for queue, (sender, wants_status) in self._viewers.items():
            if kind == "STATUS" and not wants_status:
                continue
            try:
                queue.put_nowait(frame)
            except asyncio.QueueFull:
                # Never skip a transition mid-stream. A slow viewer reconnects to
                # the latest authoritative snapshot and can inspect the saved log.
                sender.cancel()

    def status_changed(self) -> None:
        if any(wants_status for _, wants_status in self._viewers.values()):
            self.publish("STATUS", {"schema_version": "v1", **self._status()})

    async def subscribe(self, socket: WebSocket, snapshot: dict[str, Any], *, status: bool) -> None:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=128)

        async def send() -> None:
            while True:
                frame = await queue.get()
                with anyio.fail_after(10):
                    await socket.send_text(frame)

        async def unsubscribe() -> None:
            del self._viewers[queue]
            self.status_changed()

        # No await between taking the snapshot and joining the feed. An event
        # cannot slip in before HELLO or fall into a gap after the snapshot.
        queue.put_nowait(_frame("HELLO", {
            "schema_version": "v1", "server_time_ms": int(time.time() * 1000),
            "run_id": self._status()["run_id"],
        }))
        queue.put_nowait(_frame("SNAPSHOT", snapshot))
        sender = asyncio.create_task(send())
        self._viewers[queue] = sender, status
        self.status_changed()
        await stream_until_disconnect(socket, sender, unsubscribe)
