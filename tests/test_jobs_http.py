"""Exercise the public job API on loopback, with a local pipeline stand-in."""
import http.client
import json
from pathlib import Path
import re
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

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
        for invalid in ({"prompt": ""}, {"prompt": "x" * 1001}, {"duration": 17},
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

                def pipeline(prompt, duration, num_shots, include_music, *, on_event, job_id):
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
