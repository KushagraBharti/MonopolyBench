from __future__ import annotations

import asyncio
import json
from contextlib import aclosing
from typing import Any, AsyncGenerator, Callable

from anyio import CancelScope
from fastapi.responses import StreamingResponse
from starlette.types import Send

from monopoly_arena import OpenRouterClient
from monopoly_microbench import (
    MicroBatchRequest,
    MicroRunConfig,
    MicroRunRequest,
    load_scenario,
    run_batch,
)
from monopoly_microbench.runner import MicroBatch, run_fixture

from .settings import Settings


MICRO_BATCH_PARALLEL_LIMIT = 20
EventQueue = asyncio.Queue[str | asyncio.Task[Any]]


class MicroStream(StreamingResponse):
    """Close the producer even if the connection fails while sending a chunk."""

    def __init__(self, events: AsyncGenerator[str, None]):
        self._events = events
        super().__init__(
            events, media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def stream_response(self, send: Send) -> None:
        async with aclosing(self._events):
            await super().stream_response(send)


async def _events(queue: EventQueue, *tasks: asyncio.Task[Any]) -> AsyncGenerator[str, None]:
    """Keep slow browser sends outside the provider deadline. Drain each wave before advancing."""
    for task in tasks:
        task.add_done_callback(queue.put_nowait)
    remaining = len(tasks)
    try:
        while remaining:
            item = await queue.get()
            if isinstance(item, str):
                yield item
            else:
                item.result()
                remaining -= 1
    finally:
        if remaining:
            # Starlette's disconnect scope repeatedly cancels awaits. Let clients close
            # and persist their call records before the batch ledger reads them.
            with CancelScope(shield=True):
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


async def run_micro_scenario(
    *,
    settings: Settings,
    request: MicroRunRequest,
    openrouter_factory: Callable[[], OpenRouterClient],
    review: bool = False,
) -> dict[str, Any]:
    run = await run_fixture(
        MicroRunConfig(
            scenario_id=request.scenario_id,
            openrouter_model_id=request.openrouter_model_id,
            name=request.name,
            reasoning=request.reasoning,
            prompt_condition=request.prompt_condition,
        ),
        load_scenario(request.scenario_id),
        runs_dir=settings.runs_dir,
        openrouter_factory=openrouter_factory,
    )
    response = {"run_id": run.result["run_id"], "result": run.result}
    if review:
        response["review"] = run.review()
    return response


async def stream_micro_scenario(
    *,
    settings: Settings,
    request: MicroRunRequest,
) -> AsyncGenerator[str, None]:
    queue = EventQueue()

    async def stream_callback(event: dict[str, Any]) -> None:
        queue.put_nowait(_sse("llm_delta", event))

    yield _sse("status", {"state": "started"})
    task = asyncio.create_task(run_micro_scenario(
        settings=settings, request=request,
        openrouter_factory=lambda: OpenRouterClient(stream_callback=stream_callback),
    ))
    try:
        async with aclosing(_events(queue, task)) as events:
            async for message in events:
                yield message
        yield _sse("result", task.result())
        yield _sse("status", {"state": "complete"})
    except Exception as exc:
        yield _sse("error", {"message": str(exc)})


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'), ensure_ascii=True)}\n\n"


async def run_micro_batch(
    *,
    settings: Settings,
    request: MicroBatchRequest,
    openrouter_factory: Callable[[], OpenRouterClient],
) -> dict[str, Any]:
    return await run_batch(
        suite_id=request.suite_id,
        model_ids=request.openrouter_model_ids,
        prompt_condition=request.prompt_condition,
        reasoning=request.reasoning,
        scenario_ids=request.scenario_ids,
        runs_dir=settings.runs_dir,
        openrouter_factory=openrouter_factory,
    )


async def stream_micro_batch(
    *,
    settings: Settings,
    request: MicroBatchRequest,
) -> AsyncGenerator[str, None]:
    try:
        batch = MicroBatch(request, settings.runs_dir, continue_on_failure=True)
    except (ValueError, FileNotFoundError) as exc:
        yield _sse("error", {"message": str(exc)})
        return

    queue = EventQueue()

    async def run_one(scenario_id: str, model: str) -> None:
        identity = {"scenario_id": scenario_id, "model": model}

        async def stream_callback(event: dict[str, Any]) -> None:
            queue.put_nowait(_sse("llm_delta", {**event, **identity}))

        queue.put_nowait(_sse("scenario_started", identity))
        result = await batch.run_one(
            scenario_id, model, lambda: OpenRouterClient(stream_callback=stream_callback),
        )
        if result is None:
            queue.put_nowait(_sse("scenario_error", {**identity, "message": batch.failures[-1]["error"]}))
            return
        outcome = result["outcome"]
        queue.put_nowait(_sse("scenario_result", {
            "scenario_id": scenario_id,
            "model": result["model"]["openrouter_model_id"],
            "run_id": result["run_id"],
            "score": result["score"],
            **{key: outcome[key] for key in ("action", "retry_used", "fallback_used", "latency_ms")},
        }))

    limit = MICRO_BATCH_PARALLEL_LIMIT
    common = {"batch_id": batch.batch_id, "task_count": len(batch.work)}
    yield _sse("status", {**common, "state": "started", "scenario_count": len(batch.selected), "parallel_limit": limit})
    try:
        with batch.accounting():
            for index, start in enumerate(range(0, len(batch.work), limit), start=1):
                wave = batch.work[start:start + limit]
                status = {**common, "wave_index": index}
                yield _sse("status", {
                    **status, "state": "wave_started", "wave_size": len(wave),
                    "wave_scenario_ids": [scenario for scenario, _ in wave], "completed_count": len(batch.results),
                })
                tasks = [asyncio.create_task(run_one(scenario, model)) for scenario, model in wave]
                async with aclosing(_events(queue, *tasks)) as events:
                    async for message in events:
                        yield message
                yield _sse("status", {**status, "state": "wave_complete", "completed_count": len(batch.results)})
        yield _sse("batch_result", batch.finish())
        yield _sse("status", {"state": "complete", "batch_id": batch.batch_id})
    except Exception as exc:
        yield _sse("error", {"message": str(exc), "batch_id": batch.batch_id})
