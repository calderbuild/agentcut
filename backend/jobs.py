"""Lifetime of video jobs in a single server process."""
import asyncio
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import logging
import shutil
import time
import uuid

from backend.artifacts import job_directory
from backend.production import PipelineEvent

logger = logging.getLogger("agentcut.jobs")


@dataclass
class Job:
    """Status fields shared by the status endpoint, event stream and download."""
    status: str = "pending"
    progress: float = 0.0
    events: list[dict] = field(default_factory=list)
    output_path: str | None = None
    error: str | None = None
    created_at: float = field(default_factory=time.time)

    @property
    def finished(self) -> bool:
        return self.status in ("completed", "failed")

    def _record(self, event: PipelineEvent):
        self.events.append(asdict(event))
        self.progress = event.progress


class JobRegistry:
    """Only the event loop mutates jobs. Pipeline threads post their events to it."""
    def __init__(self):
        self._jobs: dict[str, Job] = {}
        self._workers: set[asyncio.Task] = set()
        self._downloads: Counter[str] = Counter()

    def submit(self, produce) -> str:
        job_id = uuid.uuid4().hex[:8]
        while job_id in self._jobs:
            job_id = uuid.uuid4().hex[:8]
        job = Job()
        self._jobs[job_id] = job
        worker = asyncio.create_task(self._run(job_id, job, produce))
        self._workers.add(worker)
        worker.add_done_callback(self._workers.discard)
        return job_id

    async def _run(self, job_id, job, produce):
        loop = asyncio.get_running_loop()
        job.status = "running"
        started = time.monotonic()
        logger.info("Job %s: pipeline started", job_id)

        def post_event(event):
            loop.call_soon_threadsafe(job._record, event)

        try:
            result = await asyncio.to_thread(produce, job_id=job_id, on_event=post_event)
            job.output_path = result["output_path"]
            job.progress = 1.0
            job.status = "completed"
            logger.info("Job %s: completed in %.1fs, output=%s", job_id,
                        time.monotonic() - started, job.output_path)
        except Exception as exc:
            job.error = str(exc)
            job.status = "failed"
            logger.exception("Job %s: failed after %.1fs: %s", job_id, time.monotonic() - started, exc)

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    @contextmanager
    def hold_output(self, job_id: str):
        self._downloads[job_id] += 1
        try:
            yield
        finally:
            self._downloads[job_id] -= 1
            if not self._downloads[job_id]:
                del self._downloads[job_id]

    def expire(self, cutoff: float, output_dir: str):
        for job_id, job in list(self._jobs.items()):
            if not job.finished or job.created_at >= cutoff or job_id in self._downloads:
                continue
            directory = job_directory(output_dir, job_id)
            try:
                shutil.rmtree(directory)
            except FileNotFoundError:
                pass
            except OSError:
                logger.exception("Job %s: could not remove expired output", job_id)
                continue
            del self._jobs[job_id]
            logger.info("Job %s: expired", job_id)

    async def wait_for_workers(self):
        await asyncio.gather(*self._workers)
