import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

with patch("backend.config.MINIMAX_API_KEY", "offline-test"):
    from backend import main

from backend.jobs import JobRegistry
from backend.pipeline import PipelineEvent


class JobLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_events_are_published_before_terminal_status(self):
        jobs = JobRegistry()

        def produce(*, on_event, job_id):
            def publish(index):
                on_event(PipelineEvent("visual", f"shot {index}", index / 100))

            with ThreadPoolExecutor(max_workers=3) as workers:
                list(workers.map(publish, range(30)))
            return {"output_path": "final.mp4"}

        job = jobs.get(jobs.submit(produce))
        self.assertEqual(job.status, "pending")
        await jobs.wait_for_workers()
        self.assertEqual((job.status, job.progress, job.output_path), ("completed", 1.0, "final.mp4"))
        self.assertCountEqual((event["message"] for event in job.events), (f"shot {i}" for i in range(30)))

    async def test_cleanup_respects_age_active_downloads_and_open_stream(self):
        jobs = JobRegistry()
        with tempfile.TemporaryDirectory() as tmp, patch.object(main, "jobs", jobs):
            def produce(*, on_event, job_id):
                directory = Path(tmp, f"job_{job_id}")
                directory.mkdir()
                output = directory / "final.mp4"
                output.write_bytes(b"video")
                on_event(PipelineEvent("editor", "done", 1.0))
                return {"output_path": str(output)}

            job_id = jobs.submit(produce)
            jobs.expire(float("inf"), tmp)
            self.assertIsNotNone(jobs.get(job_id))
            await jobs.wait_for_workers()
            job = jobs.get(job_id)
            stream = await main.stream_events(job_id)
            output = Path(job.output_path)
            jobs.expire(job.created_at, tmp)
            self.assertTrue(output.exists())

            response = await main.download_video(job_id)

            async def send(message):
                if message["type"] == "http.response.start":
                    # A second download finishes while the first response is sending.
                    with jobs.hold_output(job_id):
                        pass
                    jobs.expire(float("inf"), tmp)
                    self.assertTrue(output.exists())

            await response({"type": "http", "method": "GET", "headers": []}, None, send)
            with patch("backend.jobs.shutil.rmtree", side_effect=PermissionError), self.assertLogs(level="ERROR"):
                jobs.expire(float("inf"), tmp)
            self.assertIsNotNone(jobs.get(job_id))
            jobs.expire(float("inf"), tmp)
            self.assertIsNone(jobs.get(job_id))
            self.assertFalse(output.parent.exists())
            frames = [json.loads(frame.removeprefix("data: ")) async for frame in stream.body_iterator]
            self.assertEqual([frame["stage"] for frame in frames], ["editor", "done"])
            self.assertEqual(frames[-1]["data"], {"status": "completed", "output_path": str(output)})

    async def test_shutdown_waits_for_started_jobs(self):
        jobs = JobRegistry()
        started, release = threading.Event(), threading.Event()

        def produce(*, job_id, on_event):
            started.set()
            if not release.wait(5):
                raise RuntimeError("Test pipeline timed out")
            return {"output_path": "final.mp4"}

        with patch.object(main, "jobs", jobs):
            lifespan = main.lifespan(main.app)
            await lifespan.__aenter__()
            job = jobs.get(jobs.submit(produce))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 5))
                shutdown = asyncio.create_task(lifespan.__aexit__(None, None, None))
                with self.assertRaises(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(shutdown), 0.05)
            finally:
                release.set()
            await asyncio.wait_for(shutdown, 5)
            self.assertEqual(job.status, "completed")
