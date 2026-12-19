"""Bounded asyncio execution of independent media pipelines."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from functools import partial
from typing import Any

from ffmpeg_sdk.pipeline import Pipeline


class BatchError(RuntimeError):
    """A job failed. Its zero-based input index is available even before encoding."""

    def __init__(self, index: int, error: Exception):
        self.index = index
        super().__init__(f"Job {index} failed: {error}")


async def run_batch(
    jobs: Iterable[Pipeline],
    *,
    max_concurrency: int,
    on_progress: Callable[[int, Any], Awaitable[None] | None] | None = None,
    backend: str = "cli",
    check: bool = True,
    probe_inputs: bool = False,
    overwrite: bool = False,
    ffmpeg: str = "ffmpeg",
) -> list[Any]:
    """Run independent jobs and return their receipts in input order.

    Jobs need distinct outputs. The CLI backend calls on_progress(index, event).
    On the first failure, stop taking jobs, cancel the rest and raise BatchError
    with the original exception as its cause. Caller cancellation propagates.
    """
    if (
        isinstance(max_concurrency, bool)
        or not isinstance(max_concurrency, int)
        or max_concurrency < 1
    ):
        raise ValueError("max_concurrency must be a positive integer")

    source = iter(jobs)
    receipts: list[Any] = []
    active: dict[asyncio.Task, int] = {}
    try:
        while True:
            # Bound both the number of tasks and how far we consume a generator.
            while len(active) < max_concurrency:
                index = len(receipts)
                try:
                    job = next(source)
                except StopIteration:
                    break
                except Exception as exc:
                    raise BatchError(index, exc) from exc
                progress = partial(on_progress, index) if on_progress is not None else None
                run = job.run_async(
                    backend=backend,
                    check=check,
                    probe_inputs=probe_inputs,
                    overwrite=overwrite,
                    ffmpeg=ffmpeg,
                    on_progress=progress,
                    raise_on_error=True,
                )
                active[asyncio.create_task(run)] = index
                receipts.append(None)

            if not active:
                return receipts
            done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                index = active.pop(task)
                try:
                    receipts[index] = task.result()
                except Exception as exc:
                    raise BatchError(index, exc) from exc
    finally:
        if active:
            for task in active:
                task.cancel()
            await asyncio.gather(*active, return_exceptions=True)
