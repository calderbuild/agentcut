"""Lifetime of video jobs in a single server process."""
import asyncio
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import logging
import shutil
import time
import uuid

from backend.artifacts import reserve_job_directory
from backend.production import PipelineEvent

logger = logging.getLogger("agentcut.jobs")


class JobCapacityError(RuntimeError):
    """Raised when the active job limit has been reached."""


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
    def __init__(self, output_root: str, *, max_concurrent_jobs: int = 0):
        self._output_root = output_root
        self._max_concurrent_jobs = max_concurrent_jobs
        self._jobs: dict[str, tuple[Job, str | None]] = {}
        self._notifiers: dict[str, asyncio.Event] = {}
        self._workers: set[asyncio.Task] = set()
        self._downloads: Counter[str] = Counter()

    @property
    def active_count(self) -> int:
        return sum(1 for job, _ in self._jobs.values() if not job.finished)

    def _notify(self, job_id: str) -> None:
        event = self._notifiers.pop(job_id, None)
        if event is not None:
            event.set()

    def _record_event(self, job_id: str, job: Job, event: PipelineEvent) -> None:
        job._record(event)
        self._notify(job_id)

    async def wait_for_update(self, job_id: str, timeout: float = 15.0) -> bool:
        """Wait until the job records an event or finishes. Returns False on timeout."""
        entry = self._jobs.get(job_id)
        if entry is None or entry[0].finished:
            return True
        notifier = self._notifiers.get(job_id)
        if notifier is None:
            notifier = asyncio.Event()
            self._notifiers[job_id] = notifier
        try:
            await asyncio.wait_for(notifier.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    def submit(self, produce) -> str:
        if self._max_concurrent_jobs > 0 and self.active_count >= self._max_concurrent_jobs:
            raise JobCapacityError(
                f"Maximum concurrent jobs ({self._max_concurrent_jobs}) reached; please try again later"
            )

        while True:
            job_id = uuid.uuid4().hex[:8]
            if job_id in self._jobs:
                continue
            try:
                directory = reserve_job_directory(self._output_root, job_id)
            except OSError as exc:
                self._jobs[job_id] = (Job(status="failed", error=str(exc)), None)
                logger.exception("Job %s: could not reserve output directory", job_id)
                return job_id
            if directory is not None:
                break

        job = Job()
        self._jobs[job_id] = (job, directory)
        worker = asyncio.create_task(self._run(job_id, job, produce, directory))
        self._workers.add(worker)
        worker.add_done_callback(self._workers.discard)
        return job_id

    async def _run(self, job_id, job, produce, directory):
        loop = asyncio.get_running_loop()
        job.status = "running"
        started = time.monotonic()
        logger.info("Job %s: pipeline started", job_id)

        def post_event(event):
            loop.call_soon_threadsafe(self._record_event, job_id, job, event)

        try:
            result = await asyncio.to_thread(produce, output_dir=directory, on_event=post_event)
            job.output_path = result["output_path"]
            job.progress = 1.0
            job.status = "completed"
            logger.info("Job %s: completed in %.1fs, output=%s", job_id,
                        time.monotonic() - started, job.output_path)
        except Exception as exc:
            job.error = str(exc)
            job.status = "failed"
            logger.exception("Job %s: failed after %.1fs: %s", job_id, time.monotonic() - started, exc)
        finally:
            self._notify(job_id)

    def get(self, job_id: str) -> Job | None:
        entry = self._jobs.get(job_id)
        return entry[0] if entry is not None else None

    @contextmanager
    def hold_output(self, job_id: str):
        self._downloads[job_id] += 1
        try:
            yield
        finally:
            self._downloads[job_id] -= 1
            if not self._downloads[job_id]:
                del self._downloads[job_id]

    def expire(self, cutoff: float):
        for job_id, (job, directory) in list(self._jobs.items()):
            if not job.finished or job.created_at >= cutoff or job_id in self._downloads:
                continue
            try:
                if directory is not None:
                    shutil.rmtree(directory)
            except FileNotFoundError:
                pass
            except OSError:
                logger.exception("Job %s: could not remove expired output", job_id)
                continue
            del self._jobs[job_id]
            self._notify(job_id)
            logger.info("Job %s: expired", job_id)

    async def wait_for_workers(self):
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
