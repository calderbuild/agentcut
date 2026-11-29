"""Exercise the public job API on loopback without external provider traffic."""
import http.client
import json
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID

import requests
import uvicorn

with patch("backend.config.MINIMAX_API_KEY", "offline-test"):
    from backend import main
    from backend.pipeline import PipelineEvent


class JobHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        http_guard = patch("requests.sessions.Session.send", side_effect=AssertionError("Unexpected provider request"))
        http_guard.start()
        cls.addClassCleanup(http_guard.stop)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        cls.port = sock.getsockname()[1]
        cls.server = uvicorn.Server(uvicorn.Config(main.app, log_level="error", ws="none"))
        thread = threading.Thread(target=cls.server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()

        def shutdown():
            cls.server.should_exit = True
            thread.join(10)
            sock.close()

        cls.addClassCleanup(shutdown)
        deadline = time.monotonic() + 5
        while not cls.server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("Test API did not start")
            time.sleep(0.01)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = directory.name
        registry = patch.object(main, "jobs", main.JobRegistry(self.root))
        registry.start()
        self.addCleanup(registry.stop)

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=json.dumps(body) if body is not None else None,
                         headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    def test_health_static_and_invalid_requests(self):
        status, _, body = self.request("GET", "/api/health")
        self.assertEqual((status, json.loads(body)), (200, {"status": "ok", "service": "AgentCut"}))
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"AgentCut", body)
        for endpoint in ("status", "stream", "download"):
            with self.subTest(endpoint=endpoint):
                status, _, body = self.request("GET", f"/api/{endpoint}/missing")
                self.assertEqual((status, json.loads(body)), (404, {"detail": "Job not found"}))
        for invalid in ({"prompt": ""}, {"prompt": "   \t\n  "}, {"prompt": "x" * 1001}, {"duration": 17},
                        {"duration": 31}, {"num_shots": 0}, {"num_shots": 6}):
            with self.subTest(invalid=list(invalid)):
                status, _, _ = self.request("POST", "/api/create", {"prompt": "offline", **invalid})
                self.assertEqual(status, 422)

    def test_success_and_failure_over_http(self):
        for fail in (False, True):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as tmp:
                release = threading.Event()
                started = threading.Event()
                output = Path(tmp, "final.mp4")
                output.write_bytes(b"offline video fixture")

                def pipeline(prompt, duration, num_shots, include_music, *, on_event, output_dir):
                    self.assertEqual((prompt, duration, num_shots, include_music),
                                     ("offline", 30, 3, True))
                    on_event(PipelineEvent("director", "test", 0.15, {"shots": 3}, 100.0))
                    started.set()
                    if not release.wait(5):
                        raise RuntimeError("Test pipeline timed out")
                    if fail:
                        raise RuntimeError("test failure")
                    return {"output_path": str(output)}

                with patch.object(main, "run_pipeline", side_effect=pipeline):
                    status, _, body = self.request("POST", "/api/create", {"prompt": "offline"})
                    self.assertEqual(status, 200)
                    created = json.loads(body)
                    self.assertEqual(set(created), {"job_id"})
                    job_id = created["job_id"]
                    self.assertIsNotNone(re.fullmatch(r"[0-9a-f]{8}", job_id))
                    try:
                        self.assertTrue(started.wait(5))
                        status, _, body = self.request("GET", f"/api/status/{job_id}")
                        active = json.loads(body)
                        self.assertEqual(status, 200)
                        self.assertEqual(active["status"], "running")
                        self.assertEqual(active["progress"], 0.15)
                        self.assertEqual(active["output_path"], None)
                        status, _, body = self.request("GET", f"/api/download/{job_id}")
                        self.assertEqual((status, json.loads(body)), (400, {"detail": "Video not ready"}))
                    finally:
                        release.set()

                    status, headers, body = self.request("GET", f"/api/stream/{job_id}")
                    self.assertEqual(status, 200)
                    self.assertIn("text/event-stream", headers["Content-Type"])
                    self.assertEqual(headers["Cache-Control"], "no-cache")
                    frames = [json.loads(frame.removeprefix("data: "))
                              for frame in body.decode().split("\n\n") if frame]
                    event, done = frames
                    self.assertEqual(event, {"stage": "director", "message": "test", "progress": 0.15,
                                             "data": {"shots": 3}, "timestamp": 100.0})
                    final_status = "failed" if fail else "completed"
                    progress = 0.15 if fail else 1.0
                    output_path = None if fail else str(output)
                    self.assertEqual(done, {"stage": "done", "progress": progress,
                                            "message": "Error: test failure" if fail else "Pipeline finished",
                                            "data": {"status": final_status, "output_path": output_path}})
                    status, _, body = self.request("GET", f"/api/status/{job_id}")
                    final = json.loads(body)
                    self.assertIsInstance(final["created_at"], float)
                    self.assertEqual(final, {"created_at": active["created_at"], "error": "test failure" if fail else None,
                                             "events": [event], "output_path": output_path, "progress": progress,
                                             "status": final_status})
                    status, headers, body = self.request("GET", f"/api/download/{job_id}")
                    if fail:
                        self.assertEqual((status, json.loads(body)), (400, {"detail": "Video not ready"}))
                    else:
                        self.assertEqual((status, body), (200, output.read_bytes()))
                        self.assertEqual(headers["Content-Type"], "video/mp4")
                        self.assertIn("agentcut_output.mp4", headers["Content-Disposition"])

    def test_job_directory_collision_preserves_output_from_previous_process(self):
        previous = Path(self.root, "job_12345678")
        previous.mkdir()
        old_output = previous / "final.mp4"
        old_output.write_bytes(b"previous video")
        ids = [UUID(f"{prefix}-0000-0000-0000-000000000000") for prefix in ("12345678", "aaaaaaaa")]

        def render(*args, output_dir, on_event):
            output = Path(output_dir, "final.mp4")
            output.write_bytes(b"new video")
            return {"output_path": str(output)}

        with (
            patch("backend.jobs.uuid.uuid4", side_effect=ids),
            patch.object(main, "run_pipeline", side_effect=render),
        ):
            status, _, body = self.request("POST", "/api/create", {"prompt": "collision"})
            job_id = json.loads(body)["job_id"]
            self.request("GET", f"/api/stream/{job_id}")
            self.assertEqual(status, 200)
            self.assertEqual(old_output.read_bytes(), b"previous video")
            self.assertEqual(job_id, "aaaaaaaa")
            status, _, body = self.request("GET", f"/api/download/{job_id}")
            self.assertEqual((status, body), (200, b"new video"))

    def test_unwritable_job_root_reports_failed_job_without_starting_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "regular-file")
            root.write_bytes(b"keep")
            produce = Mock(return_value={"output_path": "unused"})
            with patch.object(main, "jobs", main.JobRegistry(str(root))), patch.object(main, "run_pipeline", produce):
                status, _, body = self.request("POST", "/api/create", {"prompt": "storage unavailable"})
                job_id = json.loads(body)["job_id"]
                self.assertEqual(status, 200)
                _, _, stream = self.request("GET", f"/api/stream/{job_id}")
                final = json.loads(stream.decode().strip().removeprefix("data: "))
                self.assertEqual((final["stage"], final["data"]), ("done", {"status": "failed", "output_path": None}))
                _, _, body = self.request("GET", f"/api/status/{job_id}")
                job = json.loads(body)
                self.assertEqual((job["status"], job["progress"], job["events"]), ("failed", 0.0, []))
                self.assertTrue(job["error"])
                produce.assert_not_called()
                self.assertEqual(root.read_bytes(), b"keep")

    def test_generated_video_download_over_http(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp, "clip.mp4")
            tone = Path(tmp, "tone.mp3")
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=128x96:d=0.5",
                "-f", "lavfi", "-i", "sine=duration=0.5", "-map", "0:v", "-c:v", "libx264",
                str(clip), "-map", "1:a", str(tone),
            ], check=True)
            shot = {"shot_number": 1, "duration": 6, "narration": "Offline", "mood": "calm"}
            scripts = iter((
                {"title": "Test", "style": "film", "total_duration": 18, "shots": [shot]},
                {"shots": [{**shot, "video_prompt": "Blue sky", "subtitle": "Offline"}]},
            ))
            audio = {"data": {"audio": tone.read_bytes().hex()}}
            fixtures = {
                "/v1/t2a_v2": audio, "/v1/music_generation": audio,
                "/v1/video_generation": {"task_id": "T1"},
                "/v1/query/video_generation?task_id=T1": {"status": "Success", "file_id": "F1"},
                "/v1/files/retrieve?file_id=F1": {"file": {"download_url": "https://media.invalid/clip"}},
                "/clip": clip.read_bytes(),
            }

            def provider(request, **kwargs):
                if request.path_url == "/v1/text/chatcompletion_v2":
                    body = {"choices": [{"message": {"content": json.dumps(next(scripts))}}]}
                else:
                    body = fixtures[request.path_url]
                response = requests.Response()
                response.status_code = 200
                response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
                return response

            clock = SimpleNamespace(monotonic=time.monotonic, sleep=lambda seconds: None)
            with (
                patch("requests.Session.send", side_effect=provider),
                patch("backend.agents.visual.time", clock),
            ):
                status, _, body = self.request("POST", "/api/create", {
                    "prompt": "Offline film", "num_shots": 1, "duration": 18, "include_music": True,
                })
                self.assertEqual(status, 200)
                job = json.loads(body)["job_id"]
                status, _, body = self.request("GET", f"/api/stream/{job}")
                self.assertEqual(status, 200)
                events = [json.loads(frame.removeprefix("data: "))
                          for frame in body.decode().split("\n\n") if frame]
                self.assertEqual((events[-1]["stage"], events[-1]["data"]["status"]), ("done", "completed"))
                self.assertEqual({event["stage"] for event in events},
                                 {"director", "script", "visual", "voice", "music", "editor", "complete", "done"})
                self.assertFalse(any(event["data"].get("skipped") for event in events))
                status, headers, video = self.request("GET", f"/api/download/{job}")
                self.assertEqual((status, headers["Content-Type"]), (200, "video/mp4"))
                streams = json.loads(subprocess.check_output([
                    "ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "json", "pipe:0",
                ], input=video))["streams"]
                self.assertEqual([stream["codec_name"] for stream in streams], ["h264", "aac"])

    def test_missing_artifact_returns_404_instead_of_500(self):
        def render(*args, output_dir, on_event):
            output = Path(output_dir, "final.mp4")
            output.write_bytes(b"temporary")
            return {"output_path": str(output)}

        with patch.object(main, "run_pipeline", side_effect=render):
            status, _, body = self.request("POST", "/api/create", {"prompt": "missing artifact"})
            self.assertEqual(status, 200)
            job_id = json.loads(body)["job_id"]
            self.request("GET", f"/api/stream/{job_id}")
            Path(self.root, f"job_{job_id}", "final.mp4").unlink()
            status, _, body = self.request("GET", f"/api/download/{job_id}")
            self.assertEqual((status, json.loads(body)), (404, {"detail": "Video file not found"}))

    def test_capacity_limit_returns_429_and_recovers_after_completion(self):
        started = threading.Event()
        release = threading.Event()

        def render(*args, output_dir, on_event):
            started.set()
            release.wait(5)
            output = Path(output_dir, "final.mp4")
            output.write_bytes(b"done")
            return {"output_path": str(output)}

        with (
            patch.object(main, "jobs", main.JobRegistry(self.root, max_concurrent_jobs=1)),
            patch.object(main, "run_pipeline", side_effect=render),
        ):
            status, _, body = self.request("POST", "/api/create", {"prompt": "job one"})
            self.assertEqual(status, 200)
            job_id = json.loads(body)["job_id"]
            try:
                self.assertTrue(started.wait(5))
                status, _, body = self.request("POST", "/api/create", {"prompt": "job two"})
                self.assertEqual(status, 429)
                self.assertIn("Maximum concurrent jobs", json.loads(body)["detail"])
            finally:
                release.set()

            self.request("GET", f"/api/stream/{job_id}")
            status, _, _ = self.request("POST", "/api/create", {"prompt": "job three"})
            self.assertEqual(status, 200)
