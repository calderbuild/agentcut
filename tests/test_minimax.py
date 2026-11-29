"""Exercise the production agents with an in-memory HTTP transport."""
import io
import json
from contextlib import ExitStack, redirect_stdout
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import requests

from backend import minimax, test_minimax as live_check
from backend.agents import director, music, script, visual, voice


def response(body, status=200):
    result = requests.Response()
    result.status_code = status
    result._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return result


def chat(text):
    return response({"choices": [{"message": {"content": text}}]})


class AgentProtocolTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.replies = []
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.out = stack.enter_context(tempfile.TemporaryDirectory())

        def send(session, request, **kwargs):
            self.calls.append((request, kwargs))
            if not self.replies:
                raise AssertionError(f"Unexpected {request.method} {urlsplit(request.url).path}")
            reply = self.replies.pop(0)
            reply.url = request.url
            return reply

        stack.enter_context(patch.object(requests.Session, "send", send))
        stack.enter_context(patch("time.sleep"))

    def test_both_writers_retry_invalid_json_with_original_context(self):
        outline = {"title": "Title", "style": "Style", "total_duration": 18, "shots": []}
        for writer, arg, tokens in ((director, "Theme", 2000), (script, outline, 3000)):
            with self.subTest(writer=writer.__name__):
                self.replies.extend([chat("broken"), chat('```json\n' + json.dumps(outline) + '\n```')])
                self.assertEqual(writer.run(arg), outline)
                first, retry = [json.loads(req.body) for req, _ in self.calls[-2:]]
                self.assertEqual(first["model"], "MiniMax-M1")
                self.assertEqual(first["temperature"], 0.7)
                self.assertEqual(first["max_tokens"], tokens)
                self.assertEqual(retry["messages"][:-2], first["messages"])
                self.assertEqual(retry["messages"][-2], {"role": "assistant", "content": "broken"})

    def test_script_preserves_provider_extensions_and_outline_metadata(self):
        outline = {"title": "Original", "style": "ink", "total_duration": 18, "shots": []}
        raw = {"shots": [{"extra": 42}], "unrecognized": "keep", "title": "model guess"}
        self.replies.append(chat(json.dumps(raw)))
        self.assertEqual(script.run(outline), {**raw, "title": "Original", "style": "ink", "total_duration": 18})

    def test_both_writers_stop_after_one_json_retry(self):
        outline = {"title": "Title", "style": "Style", "total_duration": 18, "shots": []}
        for writer, arg in ((director, "Theme"), (script, outline)):
            with self.subTest(writer=writer.__name__):
                self.replies.extend([chat("broken"), chat("still broken")])
                with self.assertRaises(json.JSONDecodeError):
                    writer.run(arg)
                self.assertEqual(self.replies, [])

    def test_agents_report_business_failure_before_reading_payload(self):
        failed = {"base_resp": {"status_msg": "quota exceeded", "status_code": 1008}}
        shots = {"shots": [{"shot_number": 3, "narration": "hello", "video_prompt": "frame"}]}
        operations = [
            ("API", lambda: director.run("theme")),
            ("TTS", lambda: voice.run(shots, output_dir=self.out)),
            ("Music", lambda: music.run("style", "mood", 18, output_dir=self.out)),
            ("API", lambda: visual.run(shots, output_dir=self.out)),
        ]
        for label, operation in operations:
            with self.subTest(label=label):
                self.replies.append(response(failed))
                with self.assertRaisesRegex(RuntimeError, f"MiniMax {label} error: quota exceeded \\(code 1008\\)"):
                    operation()
        self.assertEqual(list(Path(self.out).iterdir()), [])

    def test_hex_audio_and_distinct_voice_music_payloads(self):
        shots = {"shots": [{"shot_number": 9, "mood": "warm", "narration": "hello"}]}
        self.replies.extend([response({"data": {"audio": "ff00"}}), response({"data": {"audio": "ab12"}})])
        voice_path = Path(self.out, "voice_1.mp3")
        self.assertEqual(voice.run(shots, output_dir=self.out), [{"shot_number": 9, "audio_path": str(voice_path)}])
        music_path = Path(music.run("style", "calm", 18, output_dir=self.out))
        self.assertEqual(voice_path.read_bytes(), bytes.fromhex("ff00"))
        self.assertEqual(music_path.name, "bgm.mp3")
        self.assertEqual(music_path.read_bytes(), bytes.fromhex("ab12"))
        speech, bgm = [json.loads(req.body) for req, _ in self.calls]
        self.assertEqual((speech["model"], speech["voice_setting"]["emotion"]), ("speech-2.6-hd", "happy"))
        self.assertEqual((bgm["model"], bgm["audio_setting"]["sample_rate"]), ("music-2.0", 44100))

    def test_async_video_protocol_and_artifact(self):
        self.replies.extend([
            response({"task_id": "T1"}), response({"status": "Processing"}),
            response({"status": "Success", "file_id": "F1"}),
            response({"file": {"download_url": "https://media.invalid/clip"}}),
            response(b"video"),
        ])
        shots = {"shots": [{"shot_number": 8, "video_prompt": "frame", "duration": 10}]}
        path = Path(self.out, "shot_1.mp4")
        self.assertEqual(visual.run(shots, output_dir=self.out), [{
            "shot_number": 8, "duration": 10, "video_path": str(path),
        }])
        self.assertEqual(path.read_bytes(), b"video")
        self.assertEqual([req.path_url for req, _ in self.calls], [
            "/v1/video_generation", "/v1/query/video_generation?task_id=T1",
            "/v1/query/video_generation?task_id=T1", "/v1/files/retrieve?file_id=F1", "/clip",
        ])
        self.assertEqual(json.loads(self.calls[0][0].body)["duration"], 6)
        self.assertNotIn("Authorization", self.calls[-1][0].headers)

    def test_poll_and_file_lookup_reject_business_errors_before_payload(self):
        failed = {"base_resp": {"status_code": 1008, "status_msg": "quota exceeded"}}
        shots = {"shots": [{"shot_number": 1, "video_prompt": "frame"}]}
        for stage in ("poll", "lookup"):
            with self.subTest(stage=stage):
                self.replies.append(response({"task_id": "T1"}))
                if stage == "lookup":
                    self.replies.append(response({"status": "Success", "file_id": "F1"}))
                self.replies.append(response(failed))
                with self.assertRaisesRegex(RuntimeError, "quota exceeded"):
                    visual.run(shots, output_dir=self.out)
                self.assertEqual(list(Path(self.out).iterdir()), [])

    def test_per_request_timeout_can_override_the_default(self):
        self.replies.append(response({"status": "Processing"}))
        data = minimax.request_json("GET", "query/video_generation", timeout=3)
        self.assertEqual(data["status"], "Processing")
        self.assertEqual(self.calls[0][1]["timeout"], 3)

    def test_poll_budget_limits_sleep_and_each_request(self):
        now = 0
        sleeps = []

        def advance(seconds):
            nonlocal now
            sleeps.append(seconds)
            now += seconds

        self.replies.extend([response({"status": "Processing"}), response({"status": "Processing"})])
        with patch.object(visual, "time") as clock:
            clock.monotonic.side_effect = lambda: now
            clock.sleep.side_effect = advance
            with self.assertRaisesRegex(TimeoutError, "timed out after 25s"):
                visual.poll_task("task", max_wait=25)
        self.assertEqual(sleeps, [10, 10, 5])
        self.assertEqual([options["timeout"] for _, options in self.calls], [15, 5])

    def test_error_page_cannot_be_saved_as_video(self):
        self.replies.extend([
            response({"task_id": "T1"}), response({"status": "Success", "file_id": "F1"}),
            response({"file": {"download_url": "https://media.invalid/expired"}}),
            response(b"expired", 403),
        ])
        with self.assertRaisesRegex(RuntimeError, "Video download failed: HTTP 403"):
            visual.run({"shots": [{"shot_number": 1, "video_prompt": "frame"}]}, output_dir=self.out)
        self.assertEqual(list(Path(self.out).iterdir()), [])
        self.assertTrue(all(options["timeout"] == 120 for _, options in self.calls))

    def test_empty_choices_preserve_chat_error_context(self):
        for choices in (None, []):
            with self.subTest(choices=choices):
                self.replies.append(response({"choices": choices}))
                with self.assertRaisesRegex(RuntimeError, "MiniMax API returned empty response"):
                    director.run("theme")


    def test_smoke_command_exercises_real_agents_and_publishes_original_filenames(self):
        self.replies.extend([
            response({"data": {"audio": "ff"}}), response({"task_id": "T1"}),
            response({"status": "Success", "file_id": "F1"}),
            response({"file": {"download_url": "https://media.invalid/clip"}}), response(b"video"),
        ])
        with (
            patch.object(live_check, "OUTPUT_DIR", self.out),
            patch.object(live_check, "validate_config"),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(live_check.main(), 0)
        self.assertEqual(Path(self.out, "test_tts.mp3").read_bytes(), bytes.fromhex("ff"))
        self.assertEqual(Path(self.out, "test_video.mp4").read_bytes(), b"video")
        self.assertEqual(sorted(path.name for path in Path(self.out).iterdir()), ["test_tts.mp3", "test_video.mp4"])

    def test_smoke_rejects_empty_audio_and_empty_download(self):
        self.replies.extend([
            response({"data": {"audio": "  "}}), response({"task_id": "T1"}),
            response({"status": "Success", "file_id": "F1"}),
            response({"file": {"download_url": "https://media.invalid/clip"}}), response(b""),
        ])
        summary = io.StringIO()
        with (
            patch.object(live_check, "OUTPUT_DIR", self.out),
            patch.object(live_check, "validate_config"),
            redirect_stdout(summary),
        ):
            self.assertEqual(live_check.main(), 1)
        self.assertIn("TTS: FAIL", summary.getvalue())
        self.assertIn("Video: FAIL", summary.getvalue())
        self.assertEqual(list(Path(self.out).iterdir()), [])

    def test_smoke_command_fails_if_video_was_only_queued(self):
        self.replies.extend([
            response({"data": {"audio": "ff"}}), response({"task_id": "T1"}),
            response({"status": "Fail", "error_message": "provider failed"}),
        ])
        summary = io.StringIO()
        with (
            patch.object(live_check, "OUTPUT_DIR", self.out),
            patch.object(live_check, "validate_config"),
            redirect_stdout(summary),
        ):
            self.assertEqual(live_check.main(), 1)
        self.assertIn("Video: FAIL", summary.getvalue())
        self.assertEqual(sorted(path.name for path in Path(self.out).iterdir()), ["test_tts.mp3"])

    def test_non_object_json_triggers_retry_and_rejects_second_non_object(self):
        valid = {"title": "Recovered", "style": "ink", "total_duration": 18, "shots": []}
        self.replies.extend([chat("[1, 2, 3]"), chat(json.dumps(valid))])
        self.assertEqual(director.run("theme"), valid)

        self.replies.extend([chat('"plain string"'), chat("[]")])
        with self.assertRaisesRegex(RuntimeError, "non-object JSON"):
            director.run("theme")

    def test_http_error_and_invalid_json_include_context(self):
        self.replies.append(response(b"rate limited upstream", 429))
        with self.assertRaisesRegex(requests.HTTPError, "HTTP 429: rate limited upstream"):
            minimax.request_json("GET", "query/video_generation", operation="Poll")

        self.replies.append(response(b"<html>bad gateway</html>", 200))
        with self.assertRaisesRegex(RuntimeError, "returned invalid JSON"):
            minimax.request_json("GET", "query/video_generation", operation="Poll")

    def test_invalid_hex_audio_and_missing_download_url_leave_no_temp_files(self):
        self.replies.append(response({"data": {"audio": "not-valid-hex!"}}))
        with self.assertRaisesRegex(RuntimeError, "invalid hex audio"):
            voice.run({"shots": [{"shot_number": 1, "narration": "hello"}]}, output_dir=self.out)

        self.replies.extend([
            response({"task_id": "T1"}),
            response({"status": "Success", "file_id": "F1"}),
            response({"file": {}}),
        ])
        with self.assertRaisesRegex(RuntimeError, "missing download_url"):
            visual.run({"shots": [{"shot_number": 1, "video_prompt": "sky"}]}, output_dir=self.out)
        self.assertEqual(list(Path(self.out).iterdir()), [])

    def test_visual_progress_counts_completed_shots_out_of_order(self):
        import threading
        shot2_done = threading.Event()
        progress_calls = []

        def fake_single(shot, index, output_dir=None):
            if index == 0:
                shot2_done.wait(2)
            else:
                shot2_done.set()
            return {"shot_number": shot["shot_number"], "video_path": f"shot_{index + 1}.mp4", "duration": 6}

        shots = {"shots": [
            {"shot_number": 1, "video_prompt": "first"},
            {"shot_number": 2, "video_prompt": "second"},
        ]}
        with patch.object(visual, "generate_single_shot", side_effect=fake_single):
            results = visual.run(shots, on_progress=lambda msg, cur, tot: progress_calls.append((cur, tot)))
        self.assertEqual([r["shot_number"] for r in results], [1, 2])
        self.assertEqual(progress_calls, [(1, 2), (2, 2)])

    def test_voice_and_visual_reject_empty_shots_or_blank_narration(self):
        with self.assertRaisesRegex(ValueError, "no shots"):
            visual.run({"shots": []})
        with self.assertRaisesRegex(ValueError, "no shots"):
            voice.run({"shots": []})
        with self.assertRaisesRegex(ValueError, "empty narration"):
            voice.run({"shots": [{"shot_number": 1, "narration": "   "}]})
        self.assertEqual(self.calls, [])
