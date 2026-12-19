"""Single-process FastAPI demo. Run with python -m uvicorn examples.render_api.app:app."""

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

import intercut as ff

TERMINAL = {"succeeded", "failed", "cancelled"}


class Settings(BaseModel):
    seconds: int = Field(default=8, ge=1, le=30)
    width: Literal[320, 640] = 640


@dataclass
class Render:
    id: str
    path: Path
    settings: Settings
    state: str = "queued"
    seconds: float = 0
    frame: int = 0
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task = field(init=False)

    def snapshot(self):
        return {
            "id": self.id,
            "state": self.state,
            "frame": self.frame,
            "seconds": self.seconds,
            "limit": self.settings.seconds,
            "video": f"/renders/{self.id}/video" if self.state == "succeeded" else None,
        }

    def publish(self, state):
        self.state = state
        # Wake every subscriber. Slow clients read the newest snapshot on resume.
        self.changed.set()
        self.changed = asyncio.Event()

    def progress(self, event):
        if event.seconds is not None:
            self.seconds = event.seconds
        if event.frame is not None:
            self.frame = event.frame
        self.publish("running")

    async def events(self):
        while True:
            change = self.changed
            snapshot = self.snapshot()
            yield f"data: {json.dumps(snapshot)}\n\n"
            if snapshot["state"] in TERMINAL:
                return
            try:
                await asyncio.wait_for(change.wait(), timeout=15)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"

    async def run(self, slots, source):
        async with slots:
            self.publish("running")
            # Only the operator can choose media. Pace input for visible progress.
            inputs = (
                ["-i", source] if source else ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24"]
            )
            command = [
                "ffmpeg",
                "-re",
                *inputs,
                "-t",
                str(self.settings.seconds),
                "-map",
                "0:v:0",
                "-vf",
                f"scale={self.settings.width}:-2,format=yuv420p",
                "-c:v",
                "libx264",
                str(self.path),
            ]
            job = await asyncio.to_thread(ff.from_cli, command)
            await job.run_async(
                probe_inputs=True, overwrite=False, on_progress=self.progress, raise_on_error=True
            )

    def finish(self, task):
        # This also runs if cancel() wins before the coroutine even starts.
        if task.cancelled():
            state = "cancelled"
        elif error := task.exception():
            logging.error("Render %s failed", self.id, exc_info=error)
            state = "failed"
        else:
            state = "succeeded"
        if state != "succeeded":
            self.path.unlink(missing_ok=True)
        self.publish(state)

    def cancel(self):
        if not self.task.done() and self.state != "cancelling":
            self.publish("cancelling")
            self.task.cancel()


@asynccontextmanager
async def lifespan(app):
    with TemporaryDirectory(prefix="intercut-api-") as folder:
        app.state.folder = Path(folder)
        app.state.source = os.getenv("INTERCUT_SOURCE")
        app.state.slots = asyncio.Semaphore(2)
        app.state.jobs = {}
        try:
            yield
        finally:
            jobs = list(app.state.jobs.values())
            for job in jobs:
                job.cancel()
            await asyncio.gather(*(job.task for job in jobs), return_exceptions=True)


app = FastAPI(lifespan=lifespan)


def lookup(job_id: str) -> Render:
    job = app.state.jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Unknown render")
    return job


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(Path(__file__).with_name("index.html"))


@app.post("/renders", status_code=202)
async def submit(settings: Settings):
    jobs = app.state.jobs
    if len(jobs) >= 32:
        raise HTTPException(429, "Restart the demo to clear its 32 render slots")
    key = uuid4().hex
    job = Render(key, app.state.folder / f"{key}.mp4", settings)
    jobs[key] = job
    job.task = asyncio.create_task(job.run(app.state.slots, app.state.source))
    job.task.add_done_callback(job.finish)
    return job.snapshot()


@app.get("/renders/{job_id}")
async def status(job_id: str):
    return lookup(job_id).snapshot()


@app.get("/renders/{job_id}/events")
async def events(job_id: str):
    return StreamingResponse(
        lookup(job_id).events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.delete("/renders/{job_id}", status_code=202)
async def cancel(job_id: str):
    job = lookup(job_id)
    job.cancel()
    return job.snapshot()


@app.get("/renders/{job_id}/video")
async def video(job_id: str):
    job = lookup(job_id)
    if job.state != "succeeded":
        raise HTTPException(409, "Render has no completed video")
    return FileResponse(job.path, media_type="video/mp4")
