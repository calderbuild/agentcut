"""FastAPI server for AgentCut - AI Director Video Production Pipeline."""
import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from functools import partial
import json
import logging
import os
import time
from typing import AsyncGenerator, cast
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from backend.jobs import Job, JobCapacityError, JobRegistry
from backend.pipeline import run_pipeline
from backend.artifacts import OUTPUT_DIR
from backend.config import (
    CLEANUP_INTERVAL_SECONDS,
    CORS_ORIGINS,
    JOB_TTL_SECONDS,
    MAX_CONCURRENT_JOBS,
    validate_config,
)
from backend.production import DEFAULT_DURATION, DEFAULT_INCLUDE_MUSIC, DEFAULT_NUM_SHOTS

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("agentcut")

validate_config()

jobs = JobRegistry(OUTPUT_DIR, max_concurrent_jobs=MAX_CONCURRENT_JOBS)
_SSE_HEARTBEAT_SECONDS = 15.0


async def _cleanup_old_jobs():
    while True:
        await asyncio.sleep(CLEANUP_INTERVAL_SECONDS)
        jobs.expire(time.time() - JOB_TTL_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    cleaner = asyncio.create_task(_cleanup_old_jobs())
    try:
        yield
    finally:
        cleaner.cancel()
        with suppress(asyncio.CancelledError):
            await cleaner
        await jobs.wait_for_workers()


app = FastAPI(title="AgentCut", description="AI Director - Multi-Agent Video Production", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


class CreateVideoRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=1000)
    duration: int = Field(default=DEFAULT_DURATION, ge=18, le=30)
    num_shots: int = Field(default=DEFAULT_NUM_SHOTS, ge=1, le=5)
    include_music: bool = DEFAULT_INCLUDE_MUSIC

    @field_validator("prompt", mode="before")
    @classmethod
    def _strip_prompt(cls, value):
        return value.strip() if isinstance(value, str) else value


def _get_job(job_id: str) -> Job:
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@app.post("/api/create")
async def create_video(req: CreateVideoRequest):
    """Start a new video production job."""
    try:
        job_id = jobs.submit(partial(run_pipeline, req.prompt, req.duration, req.num_shots, req.include_music))
    except JobCapacityError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    logger.info("Job %s: created (prompt=%r, duration=%d, shots=%d, music=%s)",
                job_id, req.prompt[:60], req.duration, req.num_shots, req.include_music)
    return {"job_id": job_id}


@app.get("/api/status/{job_id}")
async def get_status(job_id: str):
    """Get current job status and progress."""
    return asdict(_get_job(job_id))


@app.get("/api/stream/{job_id}")
async def stream_events(job_id: str, request: Request = cast(Request, None)):
    """SSE stream for real-time progress updates."""
    job = _get_job(job_id)

    async def event_generator() -> AsyncGenerator[str, None]:
        last_idx = 0
        while True:
            while last_idx < len(job.events):
                event = job.events[last_idx]
                yield f"data: {json.dumps(event)}\n\n"
                last_idx += 1

            if job.finished:
                final = {
                    "stage": "done",
                    "message": "Pipeline finished" if job.status == "completed" else f"Error: {job.error}",
                    "progress": job.progress,
                    "data": {"status": job.status, "output_path": job.output_path},
                }
                yield f"data: {json.dumps(final)}\n\n"
                break

            if request is not None and await request.is_disconnected():
                break

            updated = await jobs.wait_for_update(job_id, timeout=_SSE_HEARTBEAT_SECONDS)
            if not updated and not job.finished and last_idx == len(job.events):
                yield ": keepalive\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


class VideoDownload(FileResponse):
    def __init__(self, job_id: str, path: str):
        super().__init__(path, media_type="video/mp4", filename="agentcut_output.mp4")
        self.job_id = job_id

    async def __call__(self, scope, receive, send):
        with jobs.hold_output(self.job_id):
            if not os.path.isfile(self.path):
                response = JSONResponse({"detail": "Video file not found"}, status_code=404)
                await response(scope, receive, send)
                return
            await super().__call__(scope, receive, send)


@app.get("/api/download/{job_id}")
async def download_video(job_id: str):
    """Download the final video."""
    job = _get_job(job_id)
    if job.status != "completed" or not job.output_path:
        raise HTTPException(status_code=400, detail="Video not ready")
    if not os.path.isfile(job.output_path):
        raise HTTPException(status_code=404, detail="Video file not found")
    return VideoDownload(job_id, job.output_path)


@app.get("/api/health")
async def health():
    return {"status": "ok", "service": "AgentCut"}


# Serve frontend static files (must be last - catches all unmatched routes)
_frontend_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")
if os.path.isdir(_frontend_dir):
    app.mount("/", StaticFiles(directory=_frontend_dir, html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn
    reload_enabled = os.getenv("AGENTCUT_RELOAD", "").lower() in ("1", "true", "yes")
    uvicorn.run("backend.main:app", host="0.0.0.0", port=8000, reload=reload_enabled)
