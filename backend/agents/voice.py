"""Voice Agent: generates voiceover audio via MiniMax TTS API."""
import os
from backend.artifacts import prepare_output
from backend.minimax import write_audio
from backend.production import ProgressCallback, ShotList, VoiceArtifact


def generate_tts(text: str, filename: str, voice_id: str = "English_expressive_narrator", mood: str = "neutral", output_dir: str | None = None) -> str:
    """Generate TTS audio for text, return local file path."""

    # Map mood to emotion parameter
    emotion_map = {
        "inspiring": "happy",
        "dramatic": "sad",
        "calm": "neutral",
        "energetic": "happy",
        "contemplative": "neutral",
        "exciting": "happy",
        "professional": "neutral",
        "warm": "happy",
    }
    emotion = emotion_map.get(mood, "neutral")

    payload = {
        "model": "speech-2.6-hd",
        "text": text,
        "stream": False,
        "voice_setting": {
            "voice_id": voice_id,
            "speed": 1,
            "vol": 1,
            "pitch": 0,
            "emotion": emotion,
        },
        "audio_setting": {
            "sample_rate": 32000,
            "bitrate": 128000,
            "format": "mp3",
            "channel": 1,
        },
    }

    path = os.path.join(prepare_output(output_dir), filename)
    return write_audio("t2a_v2", payload, path, operation="TTS")


def run(
    script: ShotList, on_progress: ProgressCallback | None = None, output_dir: str | None = None,
) -> list[VoiceArtifact]:
    """Generate voiceover for all shots. Returns list of audio file paths."""
    shots = script["shots"]
    if not shots:
        raise ValueError("Voice agent received no shots")
    results: list[VoiceArtifact] = []

    for i, shot in enumerate(shots):
        narration = shot["narration"].strip()
        if not narration:
            raise ValueError(f"Shot {shot['shot_number']} has empty narration")
        mood = shot.get("mood", "neutral")
        filename = f"voice_{i + 1}.mp3"
        path = generate_tts(narration, filename, mood=mood, output_dir=output_dir)
        results.append({
            "shot_number": shot["shot_number"],
            "audio_path": path,
        })
        if on_progress:
            on_progress(f"Shot {i + 1} voiceover ready", i + 1, len(shots))

    return results
