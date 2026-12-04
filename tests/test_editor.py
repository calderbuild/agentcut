"""Exercise the editor with actual clips, including short narration and optional filters."""
from array import array
import cmath
import json
import math
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from backend.agents import editor


def ffmpeg(*args):
    return subprocess.check_output(["ffmpeg", "-v", "error", "-y", *map(str, args)])


def tone_strength(samples, frequency):
    return abs(sum(value * cmath.exp(2j * math.pi * frequency * i / 8000)
                   for i, value in enumerate(samples)))


class EditorContract(unittest.TestCase):
    def test_composition(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Director's cut [draft]"
            root.mkdir()
            clip = root / "source.mp4"
            voice = root / "speech.mp3"
            music = root / "music.mp3"
            ffmpeg("-f", "lavfi", "-i", "color=blue:s=192x128:r=20:d=0.5", "-c:v", "libx264", clip)
            for dest, hz, duration in ((voice, 440, 0.18), (music, 880, 1)):
                ffmpeg("-f", "lavfi", "-i", f"sine=frequency={hz}:duration={duration}", dest)

            filters = subprocess.check_output(["ffmpeg", "-filters"], text=True, stderr=subprocess.DEVNULL)
            libass = any(row.split()[1:2] == ["subtitles"] for row in filters.splitlines())
            real_run = subprocess.run

            def without_subtitles(args, **kwargs):
                if args == ["ffmpeg", "-filters"]:
                    return subprocess.CompletedProcess(args, 0, stdout=" .. ass   V->V   Render ASS subtitles onto input video.")
                if "-vf" in args:
                    self.fail("Command requires the unavailable subtitles filter")
                return real_run(args, **kwargs)

            for bgm in (False, True):
                frames = []
                for subtitles in (False, True) if libass else (False,):
                    with self.subTest(bgm=bgm, subtitles=subtitles):
                        out = root / f"output {bgm} {subtitles}"
                        out.mkdir()
                        steps = []
                        with patch.object(subprocess, "run", side_effect=real_run if subtitles else without_subtitles):
                            result = editor.run(
                                [{"video_path": str(clip)}] * 2, [{"audio_path": str(voice)}] * 2,
                                {"shots": [{"subtitle": "First"}, {"narration": "Second"}]},
                                bgm_path=str(music) if bgm else None,
                                on_progress=lambda _, n, total: steps.append((n, total)), output_dir=str(out),
                            )
                        self.assertEqual(Path(result), out / "final.mp4")
                        self.assertEqual(steps, [(i, 4) for i in range(5)])
                        self.assertEqual((out / "subtitles.srt").read_text(),
                                         "1\n00:00:00,000 --> 00:00:00,500\nFirst\n\n"
                                         "2\n00:00:00,500 --> 00:00:01,000\nSecond\n\n")
                        info = json.loads(subprocess.check_output([
                            "ffprobe", "-v", "error", "-show_streams", "-of", "json", result,
                        ]))["streams"]
                        self.assertEqual([s["codec_name"] for s in info], ["h264", "aac"])
                        self.assertEqual(info[0]["pix_fmt"], "yuv420p")
                        self.assertAlmostEqual(float(info[0]["duration"]), 1, delta=0.05)
                        frames.append(ffmpeg("-i", result, "-frames:v", 1, "-f", "rawvideo", "-pix_fmt", "gray", "-"))
                        pcm = ffmpeg("-i", result, "-map", "0:a", "-f", "s16le", "-ar", 8000, "-ac", 1, "-")
                        all_samples = array("h", pcm)
                        early_samples = all_samples[400:1200]
                        music_energy = tone_strength(early_samples, 880)
                        voice_energy = tone_strength(early_samples, 440)
                        self.assertGreater(voice_energy, 0)
                        self.assertEqual(music_energy > voice_energy * 0.03, bgm)
                        # After short narration ends (~0.36s), BGM must keep playing rather than cutting off.
                        late_samples = all_samples[4800:7200]
                        late_music_energy = tone_strength(late_samples, 880)
                        if bgm:
                            self.assertGreater(late_music_energy, 10000)
                        else:
                            self.assertLess(late_music_energy, 1000)
                if len(frames) == 2:
                    self.assertNotEqual(*frames)

    def test_subtitle_time_rounding_and_multiline_cleanup(self):
        self.assertEqual(editor._format_time(0.9999), "00:00:01,000")
        self.assertEqual(editor._format_time(3661.9996), "01:01:02,000")
        with tempfile.TemporaryDirectory() as tmp:
            srt = editor.create_subtitle_file(
                [{"shot_number": 1, "video_prompt": "p", "narration": "n", "subtitle": "Line 1\r\n\r\nLine 2\n"}],
                [0.9999],
                Path(tmp),
            )
            self.assertEqual(Path(srt).read_text(encoding="utf-8"), "1\n00:00:00,000 --> 00:00:01,000\nLine 1\nLine 2\n\n")

    def test_empty_inputs_and_ffmpeg_errors_include_stderr(self):
        with self.assertRaisesRegex(ValueError, "no video clips"):
            editor.run([], [{"shot_number": 1, "audio_path": "a.mp3"}], {"shots": []})
        with self.assertRaisesRegex(ValueError, "no voiceover clips"):
            editor.run([{"shot_number": 1, "video_path": "v.mp4", "duration": 6}], [], {"shots": []})
        with tempfile.TemporaryDirectory() as tmp:
            bad_file = Path(tmp, "corrupt.mp4")
            bad_file.write_bytes(b"not a media file")
            with self.assertRaisesRegex(RuntimeError, r"ffprobe failed \(exit \d+\):"):
                editor.get_media_duration(bad_file)
