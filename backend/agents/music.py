"""Music Agent: generates background music via MiniMax Music API."""
import os
from backend.artifacts import prepare_output
from backend.minimax import write_audio
from backend.production import ProgressCallback


def run(
    style: str, mood: str, total_duration: int,
    on_progress: ProgressCallback | None = None, output_dir: str | None = None,
) -> str:
    """Generate background music matching the video mood. Returns local file path."""
    if on_progress:
        on_progress("Generating background music...", 0, 1)

    payload = {
        "model": "music-2.0",
        "prompt": (
            f"An instrumental background music track for a {total_duration}-second video. "
            f"Style: {style}. Mood: {mood}. "
            f"No vocals, purely instrumental. Suitable as background music for a short video. "
            f"Cinematic, polished production quality."
        ),
        "lyrics": "[Instrumental]\nBackground music\nCinematic instrumental\nSmooth and polished",
        "audio_setting": {
            "sample_rate": 44100,
            "bitrate": 128000,
            "format": "mp3",
        },
    }

    out_path = os.path.join(prepare_output(output_dir), "bgm.mp3")
    write_audio("music_generation", payload, out_path, operation="Music")

    if on_progress:
        on_progress("Background music ready", 1, 1)

    return out_path
