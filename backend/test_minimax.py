"""Run the live TTS and video smoke checks with a configured MiniMax account."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

# Support the documented "python backend/test_minimax.py" entry point.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.agents import visual, voice
from backend.artifacts import OUTPUT_DIR, prepare_output
from backend.config import validate_config


def main() -> int:
    validate_config()
    sample = {"shots": [{
        "shot_number": 1,
        "duration": 6,
        "narration": "Welcome to AgentCut, your AI film crew.",
        "video_prompt": (
            "A futuristic city skyline at sunset with flying cars and neon lights, "
            "cinematic style, smooth camera pan from left to right."
        ),
    }]}
    checks = [
        ("TTS", voice, "audio_path", "test_tts.mp3"),
        ("Video", visual, "video_path", "test_video.mp4"),
    ]
    passed = []
    with TemporaryDirectory(dir=prepare_output(OUTPUT_DIR)) as temp_dir:
        for label, agent, path_field, filename in checks:
            print(f"\nTesting {label}...")
            try:
                result = agent.run(sample, output_dir=temp_dir)
                output = Path(result[0][path_field]).replace(Path(OUTPUT_DIR, filename))
                print(f"OK: saved {output.stat().st_size} bytes to {output}")
                passed.append(label)
            except Exception as error:
                print(f"FAIL: {error}")

    print("\n=== Summary ===")
    for label, *_ in checks:
        print(f"{label}: {'PASS' if label in passed else 'FAIL'}")
    return 0 if len(passed) == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
