from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Callable

from monopoly_arena import OpenRouterClient
from monopoly_microbench import (
    MicroBatchRequest,
    MicroRunConfig,
    MicroRunRequest,
    run_batch,
    run_scenario,
)
from monopoly_microbench.runner import MicroBatch

from .settings import Settings


MICRO_BATCH_PARALLEL_LIMIT = 20


async def run_micro_scenario(
    *,
    settings: Settings,
    request: MicroRunRequest,
    openrouter_factory: Callable[[], OpenRouterClient],
) -> dict[str, Any]:
    result = await run_scenario(
        MicroRunConfig(
            scenario_id=request.scenario_id,
            openrouter_model_id=request.openrouter_model_id,
            name=request.name,
            reasoning=request.reasoning,
            prompt_condition=request.prompt_condition,
        ),
        runs_dir=settings.runs_dir,
        openrouter_factory=openrouter_factory,
    )
    return {"run_id": result["run_id"], "result": result}


async def stream_micro_scenario(
    *,
    settings: Settings,
    request: MicroRunRequest,
) -> AsyncIterator[str]:
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def stream_callback(event: dict[str, Any]) -> None:
        queue.put_nowait(_sse("llm_delta", event))

    yield _sse("status", {"state": "started"})
    task = asyncio.create_task(run_micro_scenario(
        settings=settings, request=request,
        openrouter_factory=lambda: OpenRouterClient(stream_callback=stream_callback),
    ))
    task.add_done_callback(lambda _: queue.put_nowait(None))
    try:
        while (message := await queue.get()) is not None:
            yield message
        yield _sse("result", await task)
        yield _sse("status", {"state": "complete"})
    except Exception as exc:
        yield _sse("error", {"message": str(exc)})
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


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
) -> AsyncIterator[str]:
    try:
        batch = MicroBatch(request, settings.runs_dir, continue_on_failure=True)
    except (ValueError, FileNotFoundError) as exc:
        yield _sse("error", {"message": str(exc)})
        return

    queue: asyncio.Queue[str | None] = asyncio.Queue()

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
    tasks: list[asyncio.Task[None]] = []
    try:
        for index, start in enumerate(range(0, len(batch.work), limit), start=1):
            wave = batch.work[start:start + limit]
            status = {**common, "wave_index": index}
            yield _sse("status", {
                **status, "state": "wave_started", "wave_size": len(wave),
                "wave_scenario_ids": [scenario for scenario, _ in wave], "completed_count": len(batch.results),
            })
            tasks = [asyncio.create_task(run_one(scenario, model)) for scenario, model in wave]
            for task in tasks:
                task.add_done_callback(lambda _: queue.put_nowait(None))
            remaining = len(tasks)
            while remaining:
                message = await queue.get()
                if message is None:
                    remaining -= 1
                else:
                    yield message
            await asyncio.gather(*tasks)
            tasks.clear()
            yield _sse("status", {**status, "state": "wave_complete", "completed_count": len(batch.results)})
        yield _sse("batch_result", batch.finish())
        yield _sse("status", {"state": "complete", "batch_id": batch.batch_id})
    except Exception as exc:
        yield _sse("error", {"message": str(exc), "batch_id": batch.batch_id})
    finally:
        if tasks:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            batch.write_usage()
