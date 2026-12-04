"""Agent orchestration pipeline: Director -> Script -> Visual+Voice+Music -> Editor."""
import logging
import time
from concurrent.futures import FIRST_EXCEPTION, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from typing import Any, Callable

from backend.agents import director, script, visual, voice, music, editor
from backend.artifacts import OUTPUT_DIR, job_directory, prepare_output
from backend.production import (
    DEFAULT_DURATION, DEFAULT_INCLUDE_MUSIC, DEFAULT_NUM_SHOTS, PipelineEvent, PipelineResult,
)

logger = logging.getLogger("agentcut.pipeline")


def run_pipeline(
    user_prompt: str,
    duration: int = DEFAULT_DURATION,
    num_shots: int = DEFAULT_NUM_SHOTS,
    include_music: bool = DEFAULT_INCLUDE_MUSIC,
    on_event: Callable[[PipelineEvent], None] | None = None,
    job_id: str | None = None,
    *,
    output_dir: str | None = None,
) -> PipelineResult:
    """Run the full video production pipeline.

    Args:
        user_prompt: User's creative description
        duration: Target video duration in seconds
        num_shots: Number of shots to generate
        include_music: Whether to generate background music
        on_event: Callback for progress events
        job_id: Job identifier for isolated output directory
        output_dir: Exact destination when the caller has already reserved a directory

    Returns:
        Dict with output_path and metadata
    """
    # Create job-specific output directory
    if output_dir is None and job_id:
        output_dir = job_directory(OUTPUT_DIR, job_id)
    job_output_dir = prepare_output(output_dir or OUTPUT_DIR)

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
            ratio = 1.0 if total <= 0 else current / total
            emit(stage, message, start + ratio * span)
        return report

    stages: dict[str, object] = {}

    # Stage 1: Director Agent
    emit("director", "Director is analyzing your creative vision...", 0.05)
    t0 = time.time()
    with required_stage("director", "Director failed", 0.05):
        outline = director.run(user_prompt, duration, num_shots)
        title = outline["title"]
        outline_shots = outline["shots"]
        if not isinstance(outline_shots, list) or not outline_shots:
            raise ValueError("Director returned no shots")
        shot_count = len(outline_shots)
    logger.info("Director completed in %.1fs", time.time() - t0)
    stages["director"] = outline
    emit("director", f"Outline ready: {title} ({shot_count} shots)", 0.15,
         {"title": title, "shots": shot_count})

    # Stage 2: Script Agent
    emit("script", "Scriptwriter is crafting detailed production specs...", 0.20)
    t0 = time.time()
    with required_stage("script", "Script failed", 0.20):
        production_script = script.run(outline)
        script_shots = production_script["shots"]
        if not isinstance(script_shots, list) or not script_shots:
            raise ValueError("Script returned no shots")
        script_preview = [
            {"shot": s["shot_number"], "subtitle": s.get("subtitle", ""), "narration": s.get("narration", "")[:50]}
            for s in script_shots
        ]
    logger.info("Script completed in %.1fs", time.time() - t0)
    stages["script"] = production_script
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
        except Exception as e:
            logger.warning("Music agent failed: %s", e, exc_info=True)
            emit("music", f"Music generation skipped: {e}", 0.78, {"level": "warning", "skipped": True})
            return None

        emit("music", "Background music composed", 0.78)
        return path

    # Run Visual, Voice, and Music concurrently
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=3) as executor:
        visual_future = executor.submit(
            visual.run, production_script, on_progress=progress_callback("visual", 0.35, 0.25),
            output_dir=job_output_dir,
        )
        voice_future = executor.submit(run_voice)
        music_future = executor.submit(run_music)

        required_futures: list[Future[Any]] = [visual_future, voice_future]
        done, pending = wait(required_futures, return_when=FIRST_EXCEPTION)
        failed_first = next((future for future in done if future.exception() is not None), None)
        if failed_first is not None:
            for future in (*pending, music_future):
                future.cancel()
            if failed_first is voice_future:
                with required_stage("voice", "Voice generation failed", 0.70):
                    voice_future.result()
            else:
                with required_stage("visual", "Visual generation failed", 0.60):
                    visual_future.result()

        with required_stage("visual", "Visual generation failed", 0.60):
            video_results = visual_future.result()
            stages["visual"] = [
                {"shot": r["shot_number"], "path": r["video_path"]} for r in video_results
            ]

        with required_stage("voice", "Voice generation failed", 0.70):
            voice_results = voice_future.result()
            stages["voice"] = [
                {"shot": r["shot_number"], "path": r["audio_path"]} for r in voice_results
            ]

        bgm_path = music_future.result()
    logger.info("Parallel stage (visual+voice+music) completed in %.1fs", time.time() - t0)

    if bgm_path:
        stages["music"] = {"path": bgm_path}

    # Stage 4: Editor Agent
    emit("editor", "Editor is compositing the final video...", 0.80)
    t0 = time.time()

    with required_stage("editor", "Editor failed", 0.80):
        output_path = editor.run(
            video_results, voice_results, production_script,
            bgm_path=bgm_path, on_progress=progress_callback("editor", 0.80, 0.18), output_dir=job_output_dir,
        )
    logger.info("Editor completed in %.1fs", time.time() - t0)

    emit("complete", "Your video is ready!", 1.0, {"output_path": output_path})

    return {"stages": stages, "output_path": output_path}
