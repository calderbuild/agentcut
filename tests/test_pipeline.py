"""Public orchestration contract, with only the six agent interfaces replaced."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from backend import pipeline


class PipelineContract(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = stack.enter_context(TemporaryDirectory())
        stack.enter_context(patch.object(pipeline, "OUTPUT_DIR", self.root))
        self.events = []
        self.outline = {"title": "Title", "style": "ink", "total_duration": 18, "shots": [{"mood": "calm"}]}
        self.script = {"shots": [{"shot_number": 4, "subtitle": "text", "narration": "n" * 60}]}
        results = {
            "director": self.outline, "script": self.script,
            "visual": [{"shot_number": 4, "video_path": "clip"}],
            "voice": [{"shot_number": 4, "audio_path": "speech"}],
            "music": "bgm", "editor": "final.mp4",
        }
        self.agents = {name: stack.enter_context(patch.object(getattr(pipeline, name), "run", return_value=value))
                       for name, value in results.items()}

    def render(self, **kwargs):
        return pipeline.run_pipeline("theme", on_event=self.events.append, **kwargs)

    def test_parallel_join_and_public_contract(self):
        rendezvous = Barrier(3, timeout=4)

        def parallel_result(name):
            def generate(*args, **kwargs):
                rendezvous.wait()
                return self.agents[name].return_value
            return generate

        for name in ("visual", "voice", "music"):
            self.agents[name].side_effect = parallel_result(name)
        result = self.render(job_id="example")
        folder = str(Path(self.root, "job_example"))
        self.assertTrue(Path(folder).is_dir())
        self.agents["director"].assert_called_once_with("theme", 30, 3)
        self.agents["script"].assert_called_once_with(self.outline)
        self.agents["music"].assert_called_once_with("ink", "calm", 18, output_dir=folder)
        edit = self.agents["editor"].call_args
        self.assertEqual(edit.args, (self.agents["visual"].return_value, self.agents["voice"].return_value, self.script))
        self.assertEqual((edit.kwargs["output_dir"], edit.kwargs["bgm_path"]), (folder, "bgm"))
        self.assertEqual(result, {"output_path": "final.mp4", "stages": {
            "director": self.outline, "script": self.script, "music": {"path": "bgm"},
            "visual": [{"shot": 4, "path": "clip"}], "voice": [{"shot": 4, "path": "speech"}],
        }})
        stages = [e.stage for e in self.events]
        self.assertEqual(stages[:4], ["director", "director", "script", "script"])
        self.assertEqual(set(stages[4:-2]), {"visual", "voice", "music"})
        self.assertEqual(stages[-2:], ["editor", "complete"])
        self.assertEqual(self.events[3].data["script_preview"], [{"shot": 4, "subtitle": "text", "narration": "n"*50}])
        self.assertEqual(self.events[-1].data, {"output_path": "final.mp4"})

    def test_music_disabled_or_failed_still_completes(self):
        self.agents["music"].side_effect = RuntimeError("unavailable")
        for enabled, level in ((False, "info"), (True, "warning")):
            with self.subTest(enabled=enabled):
                self.events.clear()
                result = self.render(include_music=enabled)
                self.assertNotIn("music", result["stages"])
                self.assertIsNone(self.agents["editor"].call_args.kwargs["bgm_path"])
                self.assertEqual(self.agents["editor"].call_args.kwargs["output_dir"], self.root)
                self.assertEqual(self.agents["music"].call_count, int(enabled))
                skipped = [e for e in self.events if e.data.get("skipped")]
                self.assertEqual([(e.stage, e.data["level"]) for e in skipped], [("music", level)])

    def test_required_stage_reports_failure_and_stops(self):
        for stage in ("director", "script", "visual", "voice", "editor"):
            with self.subTest(stage=stage):
                self.events.clear()
                agent = self.agents[stage]
                agent.side_effect = ValueError("invalid")
                with self.assertRaisesRegex(RuntimeError, f"^{stage.capitalize()} agent failed: invalid$") as failure:
                    self.render()
                self.assertIsInstance(failure.exception.__cause__, ValueError)
                errors = [e for e in self.events if e.data.get("level") == "error"]
                self.assertEqual([e.stage for e in errors], [stage])
                self.assertNotIn("complete", [e.stage for e in self.events])
                agent.side_effect = None
