"""Editor Agent: composites video clips, voiceover, music, and subtitles via ffmpeg."""
import os
import subprocess
import json
from pathlib import Path

from backend.artifacts import prepare_output
from backend.production import ProgressCallback, ScriptShot, ShotList, VideoArtifact, VoiceArtifact

_FFMPEG_TIMEOUT = 300
_FFPROBE_TIMEOUT = 30


def _run_media_cmd(cmd: list[str | Path], *, cwd: Path | None = None, timeout: int = _FFMPEG_TIMEOUT) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        if len(detail) > 500:
            detail = "..." + detail[-500:]
        raise RuntimeError(f"{cmd[0]} failed (exit {result.returncode}): {detail or 'no output'}")
    return result


def get_media_duration(filepath: str | Path) -> float:
    """Get duration of a media file in seconds using ffprobe."""
    result = _run_media_cmd(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", filepath],
        timeout=_FFPROBE_TIMEOUT,
    )
    info = json.loads(result.stdout)
    duration = float(info["format"]["duration"])
    if duration <= 0:
        raise RuntimeError(f"ffprobe returned non-positive duration ({duration}) for {filepath}")
    return duration


def _clean_subtitle_text(text: str) -> str:
    lines = [line.strip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(line for line in lines if line)


def create_subtitle_file(shots: list[ScriptShot], video_durations: list[float], output_dir: Path) -> str:
    """Create an SRT subtitle file from shot data."""
    srt_path = os.path.join(output_dir, "subtitles.srt")
    offset = 0.0

    with open(srt_path, "w", encoding="utf-8") as f:
        for i, shot in enumerate(shots):
            duration = video_durations[i] if i < len(video_durations) else shot.get("duration", 6)
            start = offset
            end = offset + duration
            subtitle_text = _clean_subtitle_text(shot.get("subtitle", shot.get("narration", "")))

            f.write(f"{i + 1}\n")
            f.write(f"{_format_time(start)} --> {_format_time(end)}\n")
            f.write(f"{subtitle_text}\n\n")

            offset = end

    return srt_path


def _format_time(seconds: float) -> str:
    """Format seconds to SRT time format HH:MM:SS,mmm without millisecond overflow."""
    total_ms = max(0, round(seconds * 1000))
    total_seconds, ms = divmod(total_ms, 1000)
    minutes, s = divmod(total_seconds, 60)
    hours, m = divmod(minutes, 60)
    return f"{hours:02d}:{m:02d}:{s:02d},{ms:03d}"


def _concat(paths: list[str], manifest: Path, output: Path) -> Path:
    """Join streams without re-encoding, using the concat demuxer's quoting rules."""
    if not paths:
        raise ValueError(f"No media files to concatenate for {output.name}")
    with manifest.open("w", encoding="utf-8") as listing:
        for path in paths:
            quoted = os.path.abspath(path).replace("'", "'\\''")
            listing.write(f"file '{quoted}'\n")

    _run_media_cmd([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(manifest),
        "-c", "copy", str(output),
    ])
    return output


def run(
    video_results: list[VideoArtifact],
    voice_results: list[VoiceArtifact],
    script: ShotList,
    bgm_path: str | None = None,
    on_progress: ProgressCallback | None = None,
    output_dir: str | None = None,
) -> str:
    """Composite final video with voiceover, music, and subtitles. Returns output path."""
    if not video_results:
        raise ValueError("Editor received no video clips")
    if not voice_results:
        raise ValueError("Editor received no voiceover clips")

    directory = Path(prepare_output(output_dir))
    if on_progress:
        on_progress("Starting video composition...", 0, 4)

    # Step 1: Concatenate video clips
    video_paths = [r["video_path"] for r in video_results]
    concat_video = _concat(video_paths, directory / "concat_list.txt", directory / "concat.mp4")
    if on_progress:
        on_progress("Video clips merged", 1, 4)

    # Step 2: Concatenate voiceover audio
    audio_paths = [r["audio_path"] for r in voice_results]
    concat_audio = _concat(audio_paths, directory / "audio_concat_list.txt", directory / "narration.mp3")
    if on_progress:
        on_progress("Voiceover merged", 2, 4)

    # Step 3: Create subtitles
    video_durations = []
    for vpath in video_paths:
        try:
            video_durations.append(get_media_duration(vpath))
        except Exception:
            video_durations.append(6.0)

    srt_path = create_subtitle_file(script["shots"], video_durations, directory)
    if on_progress:
        on_progress("Subtitles created", 3, 4)

    # Step 4: Final composition
    output_path = directory / "final.mp4"
    video_duration = get_media_duration(concat_video)

    cmd: list[str | Path] = ["ffmpeg", "-y", "-i", str(concat_video.resolve()), "-i", str(concat_audio.resolve())]
    audio_stream = "1:a"
    if bgm_path and os.path.exists(bgm_path):
        audio_stream = "[mixed]"
        cmd.extend([
            "-stream_loop", "-1", "-i", os.path.abspath(bgm_path), "-filter_complex",
            f"[2:a]atrim=0:{video_duration},asetpts=PTS-STARTPTS,volume=0.2[bgm];"
            "[1:a]volume=1.0[narr];[narr][bgm]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0[mixed]",
        ])

    filters = subprocess.run(["ffmpeg", "-filters"], capture_output=True, text=True, timeout=_FFPROBE_TIMEOUT).stdout
    if any(row.split()[1:2] == ["subtitles"] for row in filters.splitlines()):
        # Use the job directory as cwd so user paths never enter the filter language.
        style = "FontSize=24,PrimaryColour=&HFFFFFF,OutlineColour=&H000000,BorderStyle=3,Outline=2,Shadow=0,MarginV=30"
        cmd.extend(["-vf", f"subtitles={Path(srt_path).name}:force_style='{style}'"])

    cmd.extend([
        "-map", "0:v", "-map", audio_stream,
        "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-c:a", "aac", "-b:a", "192k",
        "-t", str(video_duration), str(output_path.resolve()),
    ])
    _run_media_cmd(cmd, cwd=directory)
    if on_progress:
        on_progress("Final video ready!", 4, 4)

    return str(output_path)
