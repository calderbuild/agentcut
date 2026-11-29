"""Agent orchestration pipeline: Director -> Script -> Visual+Voice+Music -> Editor."""
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable

from backend.agents import director, script, visual, voice, music, editor
from backend.config import OUTPUT_DIR

logger = logging.getLogger("agentcut.pipeline")


@dataclass
class PipelineEvent:
    stage: str
    message: str
    progress: float  # 0.0 to 1.0
    data: dict = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)


def run_pipeline(
    user_prompt: str,
    duration: int = 30,
    num_shots: int = 3,
    include_music: bool = True,
    on_event: Callable[[PipelineEvent], None] = None,
    job_id: str = None,
) -> dict:
    """Run the full video production pipeline.

    Args:
        user_prompt: User's creative description
        duration: Target video duration in seconds
        num_shots: Number of shots to generate
        include_music: Whether to generate background music
        on_event: Callback for progress events
        job_id: Job identifier for isolated output directory

    Returns:
        Dict with output_path and metadata
    """
    # Create job-specific output directory
    if job_id:
        job_output_dir = os.path.join(OUTPUT_DIR, f"job_{job_id}")
    else:
        job_output_dir = OUTPUT_DIR
    os.makedirs(job_output_dir, exist_ok=True)

    def emit(stage, message, progress, data=None):
        if on_event:
            on_event(PipelineEvent(stage, message, progress, data or {}))

    @contextmanager
    def required_stage(stage, failure, progress):
        try:
            yield
        except Exception as exc:
            message = f"{stage.capitalize()} agent failed: {exc}"
            logger.exception(message)
            emit(stage, f"{failure}: {exc}", progress, {"level": "error"})
            raise RuntimeError(message) from exc

    def progress_callback(stage, start, span):
        def report(message, current, total):
            emit(stage, message, start + current / total * span)
        return report

    result = {"stages": {}}

    # Stage 1: Director Agent
    emit("director", "Director is analyzing your creative vision...", 0.05)
    t0 = time.time()
    with required_stage("director", "Director failed", 0.05):
        outline = director.run(user_prompt, duration, num_shots)
    logger.info("Director completed in %.1fs", time.time() - t0)
    result["stages"]["director"] = outline
    emit("director", f"Outline ready: {outline['title']} ({len(outline['shots'])} shots)", 0.15,
         {"title": outline["title"], "shots": len(outline["shots"])})

    # Stage 2: Script Agent
    emit("script", "Scriptwriter is crafting detailed production specs...", 0.20)
    t0 = time.time()
    with required_stage("script", "Script failed", 0.20):
        production_script = script.run(outline)
    logger.info("Script completed in %.1fs", time.time() - t0)
    result["stages"]["script"] = production_script
    # Send script preview data to frontend
    script_preview = [
        {"shot": s["shot_number"], "subtitle": s.get("subtitle", ""), "narration": s.get("narration", "")[:50]}
        for s in production_script.get("shots", [])
    ]
    emit("script", "Production script finalized", 0.30, {"script_preview": script_preview})

    # Stage 3: Visual + Voice + Music (truly parallel)
    emit("visual", "Visual team is generating video clips...", 0.35)

    def run_voice():
        emit("voice", "Voice artist is recording narration...", 0.60)
        return voice.run(
            production_script, on_progress=progress_callback("voice", 0.60, 0.10),
            output_dir=job_output_dir,
        )

    def run_music():
        if not include_music:
            emit("music", "Music disabled by user", 0.78, {"level": "info", "skipped": True})
            return None
        emit("music", "Composer is creating background music...", 0.72)
        try:
            mood = outline["shots"][0].get("mood", "inspiring")
            path = music.run(outline["style"], mood, outline["total_duration"], output_dir=job_output_dir)
            emit("music", "Background music composed", 0.78)
            return path
        except Exception as e:
            logger.warning("Music agent failed: %s", e, exc_info=True)
            emit("music", f"Music generation skipped: {e}", 0.78, {"level": "warning", "skipped": True})
            return None

    # Run Visual, Voice, and Music concurrently
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=3) as executor:
        visual_future = executor.submit(
            visual.run, production_script, on_progress=progress_callback("visual", 0.35, 0.25),
            output_dir=job_output_dir,
        )
        voice_future = executor.submit(run_voice)
        music_future = executor.submit(run_music)

        with required_stage("visual", "Visual generation failed", 0.60):
            video_results = visual_future.result()

        with required_stage("voice", "Voice generation failed", 0.70):
            voice_results = voice_future.result()

        bgm_path = music_future.result()
    logger.info("Parallel stage (visual+voice+music) completed in %.1fs", time.time() - t0)

    result["stages"]["visual"] = [
        {"shot": r["shot_number"], "path": r["video_path"]} for r in video_results
    ]
    result["stages"]["voice"] = [
        {"shot": r["shot_number"], "path": r["audio_path"]} for r in voice_results
    ]
    if bgm_path:
        result["stages"]["music"] = {"path": bgm_path}

    # Stage 4: Editor Agent
    emit("editor", "Editor is compositing the final video...", 0.80)
    t0 = time.time()

    with required_stage("editor", "Editor failed", 0.80):
        output_path = editor.run(
            video_results, voice_results, production_script,
            bgm_path=bgm_path, on_progress=progress_callback("editor", 0.80, 0.18), output_dir=job_output_dir,
        )
    logger.info("Editor completed in %.1fs", time.time() - t0)

    result["output_path"] = output_path
    emit("complete", "Your video is ready!", 1.0, {"output_path": output_path})

    return result
