import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

with patch("backend.config.MINIMAX_API_KEY", "offline-test"):
    from backend import main

from backend.jobs import JobRegistry
from backend.pipeline import PipelineEvent


class JobLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.jobs = JobRegistry(directory.name)

    async def test_parallel_events_are_published_before_terminal_status(self):
        jobs = self.jobs

        def produce(*, on_event, output_dir):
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
        jobs = self.jobs
        with patch.object(main, "jobs", jobs):
            def produce(*, on_event, output_dir):
                output = Path(output_dir, "final.mp4")
                output.write_bytes(b"video")
                on_event(PipelineEvent("editor", "done", 1.0))
                return {"output_path": str(output)}

            job_id = jobs.submit(produce)
            jobs.expire(float("inf"))
            self.assertIsNotNone(jobs.get(job_id))
            await jobs.wait_for_workers()
            job = jobs.get(job_id)
            stream = await main.stream_events(job_id)
            output = Path(job.output_path)
            jobs.expire(job.created_at)
            self.assertTrue(output.exists())

            response = await main.download_video(job_id)

            async def send(message):
                if message["type"] == "http.response.start":
                    # A second download finishes while the first response is sending.
                    with jobs.hold_output(job_id):
                        pass
                    jobs.expire(float("inf"))
                    self.assertTrue(output.exists())

            await response({"type": "http", "method": "GET", "headers": []}, None, send)
            with patch("backend.jobs.shutil.rmtree", side_effect=PermissionError), self.assertLogs(level="ERROR"):
                jobs.expire(float("inf"))
            self.assertIsNotNone(jobs.get(job_id))
            jobs.expire(float("inf"))
            self.assertIsNone(jobs.get(job_id))
            self.assertFalse(output.parent.exists())
            frames = [json.loads(frame.removeprefix("data: ")) async for frame in stream.body_iterator]
            self.assertEqual([frame["stage"] for frame in frames], ["editor", "done"])
            self.assertEqual(frames[-1]["data"], {"status": "completed", "output_path": str(output)})

    async def test_expiry_preserves_directory_after_a_failed_reservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs = JobRegistry(tmp)
            with patch("backend.jobs.reserve_job_directory", side_effect=PermissionError("denied")), self.assertLogs(level="ERROR"):
                job_id = jobs.submit(Mock(side_effect=AssertionError("Pipeline unexpectedly started")))
            self.assertEqual(jobs.get(job_id).status, "failed")
            # Another process later owns this ID on disk. Only our in-memory failure expires.
            other = Path(tmp, f"job_{job_id}")
            other.mkdir()
            artifact = other / "final.mp4"
            artifact.write_bytes(b"previous production")
            jobs.expire(float("inf"))
            self.assertIsNone(jobs.get(job_id))
            self.assertEqual(artifact.read_bytes(), b"previous production")

    async def test_shutdown_waits_for_started_jobs(self):
        jobs = self.jobs
        started, release = threading.Event(), threading.Event()

        def produce(*, output_dir, on_event):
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

    async def test_event_driven_stream_wakes_immediately_on_new_events(self):
        jobs = self.jobs
        proceed = threading.Event()

        def produce(*, output_dir, on_event):
            proceed.wait(5)
            on_event(PipelineEvent("director", "outline", 0.15))
            return {"output_path": "final.mp4"}

        with patch.object(main, "jobs", jobs):
            job_id = jobs.submit(produce)
            stream = await main.stream_events(job_id)

            async def collect():
                return [json.loads(frame.removeprefix("data: "))
                        async for frame in stream.body_iterator if frame.startswith("data: ")]

            reader = asyncio.create_task(collect())
            await asyncio.sleep(0.02)
            started = asyncio.get_running_loop().time()
            proceed.set()
            frames = await asyncio.wait_for(reader, 0.5)
            elapsed = asyncio.get_running_loop().time() - started
            self.assertLess(elapsed, 0.4)
            self.assertEqual([f["stage"] for f in frames], ["director", "done"])
