"""Visual Agent: generates video clips via MiniMax Hailuo API."""
import os
import time
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from backend.config import REQUEST_TIMEOUT
from backend.artifacts import prepare_output
from backend.minimax import request_json
from backend.production import ProgressCallback, ScriptShot, ShotList, VideoArtifact


def create_video_task(prompt: str, duration: int = 6) -> str:
    """Submit a video generation task, return task_id."""
    payload = {
        "prompt": prompt,
        "model": "MiniMax-Hailuo-2.3",
        "duration": min(duration, 6),  # Hailuo supports 6s or 10s
        "resolution": "1080P",
    }
    data = request_json("POST", "video_generation", json=payload)
    task_id = data.get("task_id", "")
    if not task_id:
        raise RuntimeError("Video task creation failed: missing task_id")
    return task_id


def poll_task(task_id: str, max_wait: int = 300) -> str:
    """Poll until video generation completes, return file_id."""
    deadline = time.monotonic() + max_wait
    while (remaining := deadline - time.monotonic()) > 0:
        time.sleep(min(10, remaining))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        data = request_json(
            "GET", "query/video_generation", params={"task_id": task_id},
            timeout=min(REQUEST_TIMEOUT, remaining),
        )
        status = data.get("status", "Unknown")
        if status == "Success":
            return data["file_id"]
        elif status == "Fail":
            raise RuntimeError(f"Video generation failed: {data.get('error_message')}")
    raise TimeoutError(f"Video generation timed out after {max_wait}s")


def download_file(file_id: str, filename: str, output_dir: str | None = None) -> str:
    """Download video file by file_id, return local path."""
    data = request_json("GET", "files/retrieve", params={"file_id": file_id})
    download_url = data["file"]["download_url"]

    out_path = os.path.join(prepare_output(output_dir), filename)
    video_resp = requests.get(download_url, timeout=REQUEST_TIMEOUT)
    if not video_resp.ok:
        raise RuntimeError(f"Video download failed: HTTP {video_resp.status_code}")
    content = video_resp.content
    if not content:
        raise RuntimeError("Video download failed: empty response")
    with open(out_path, "wb") as f:
        f.write(content)
    return out_path


def generate_single_shot(shot: ScriptShot, index: int, output_dir: str | None = None) -> VideoArtifact:
    """Generate video for a single shot. Returns dict with shot info and local path."""
    prompt = shot["video_prompt"]
    duration = shot.get("duration", 6)

    task_id = create_video_task(prompt, duration)
    file_id = poll_task(task_id)
    filename = f"shot_{index + 1}.mp4"
    local_path = download_file(file_id, filename, output_dir)

    return {
        "shot_number": shot["shot_number"],
        "video_path": local_path,
        "duration": duration,
    }


def run(
    script: ShotList, on_progress: ProgressCallback | None = None, output_dir: str | None = None,
) -> list[VideoArtifact]:
    """Generate video clips for all shots in parallel. Returns list of shot results."""
    shots = script["shots"]
    results: dict[int, VideoArtifact] = {}

    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = {}
        for i, shot in enumerate(shots):
            future = executor.submit(generate_single_shot, shot, i, output_dir)
            futures[future] = i

        for future in as_completed(futures):
            idx = futures[future]
            result = future.result()
            results[idx] = result
            if on_progress:
                on_progress(f"Shot {idx + 1} video ready", idx + 1, len(shots))

    return [results[index] for index in range(len(shots))]
