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
                        self.assertAlmostEqual(float(info[0]["duration"]), 1, delta=0.05)
                        frames.append(ffmpeg("-i", result, "-frames:v", 1, "-f", "rawvideo", "-pix_fmt", "gray", "-"))
                        pcm = ffmpeg("-i", result, "-map", "0:a", "-f", "s16le", "-ar", 8000, "-ac", 1, "-")
                        samples = array("h", pcm)[400:1200]
                        music_energy = tone_strength(samples, 880)
                        voice_energy = tone_strength(samples, 440)
                        self.assertGreater(voice_energy, 0)
                        self.assertEqual(music_energy > voice_energy * 0.03, bgm)
                if len(frames) == 2:
                    self.assertNotEqual(*frames)
