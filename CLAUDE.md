# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Start dev server (serves both API and frontend at http://localhost:8000)
python -m backend.main

# Install dependencies
pip install -r backend/requirements.txt

# Test MiniMax API connectivity
python backend/test_minimax.py

# Docker
docker compose up  # requires .env with MINIMAX_API_KEY

# Required system dependency
# ffmpeg must be installed (brew install ffmpeg / apt install ffmpeg libass-dev)
# libass is needed for subtitle burn-in; videos still work without it
```

FastAPI serves the static frontend without a build step. Run the offline suite with `python -m unittest discover -s tests` and `node --test tests/frontend.test.cjs`. CI also runs Pyright against the backend. See the [architecture map](docs/architecture/README.md) for ownership and verification.

## Architecture

Multi-agent video production pipeline. User prompt goes through 6 agents, producing a final MP4.

```
POST /api/create  -->  background thread runs pipeline  -->  SSE via GET /api/stream/{job_id}

Pipeline stages (media generation runs in parallel):
  Director (MiniMax M1 LLM)    -> shot outline JSON
  Script   (MiniMax M1 LLM)    -> production script with video_prompt, narration, subtitle per shot
  Visual   (Hailuo 2.3 video)  -> parallel video clips (ThreadPoolExecutor, max_workers=3)
  Voice    (Speech-2.6-HD TTS) -> sequential narration audio per shot
  Music    (Music-2.0)         -> single background track (optional)
  Editor   (ffmpeg)            -> concat videos, mix audio, burn subtitles -> final.mp4
```

**Key data flow:** Each agent's `run()` returns structured data consumed by the next agent. Director outputs `{title, style, total_duration, shots[]}`. Script enriches each shot with `video_prompt` (optimized for Hailuo), polished `narration`, and `subtitle`. Visual/Voice/Music produce file paths. Editor composites everything via ffmpeg subprocess calls.

**Parallelism model:** `pipeline.py` runs Visual, Voice, Music in a `ThreadPoolExecutor(max_workers=3)`. Visual agent internally uses another `ThreadPoolExecutor(max_workers=3)` to generate individual shots concurrently. Voice generates shots sequentially within its thread.

**Hailuo video generation is async (3-step):** `visual.py` must POST to create a task -> poll `query/video_generation` every 10s (up to 5 min timeout) -> download via `files/retrieve`. Never try to get video results directly from the creation call.

**Provider requests:** `config.py` owns HTTP session configuration (per-thread `get_api_session()` with pooled adapters) and optional runtime env vars (`AGENTCUT_CORS_ORIGINS`, `AGENTCUT_MAX_CONCURRENT_JOBS`, `AGENTCUT_JOB_TTL_SECONDS`, `AGENTCUT_CLEANUP_INTERVAL_SECONDS`, `AGENTCUT_RELOAD`). `minimax.py` passes request timeouts explicitly, validates HTTP/JSON/business errors, writes media atomically via temp files, and downloads signed video files separately without sending `Authorization`. Director and Script keep their local LLM entry points and code fence helpers while sharing the JSON-object retry policy.

**Job lifecycle:** `jobs.py` owns in-memory jobs, worker events, event-driven SSE notifications (`wait_for_update`), optional concurrency limits, download lifetimes (`hold_output`), and expiration. `artifacts.py` reserves an output directory atomically for each HTTP job.

**Frontend events:** `frontend/jobs.js` supplies `checkHealth`, `createJob`, and cancellable `watchJob` (SSE + polling tail replay). The page binds stage events to matching card IDs. The architecture and browser tests check this contract.

**API endpoints:**

| Endpoint | Method | Description |
|---|---|---|
| `/api/create` | POST | Start job. Body: `{prompt (1-1000 non-blank), duration (18-30), num_shots (1-5), include_music}` |
| `/api/stream/{job_id}` | GET | Event-driven SSE stream with 15s keepalive heartbeats |
| `/api/status/{job_id}` | GET | Poll job status snapshot and event history |
| `/api/download/{job_id}` | GET | Download final MP4 (protected against concurrent expiry) |
| `/api/health` | GET | Health check |

**MiniMax API response patterns:**
- LLM (Director/Script): response in `choices[0].message.content` (must parse as JSON object; 1 automatic retry)
- TTS (Voice): audio returned as hex-encoded bytes in `data.audio`, decode with `bytes.fromhex()`
- Video (Visual): async 3-step (see Hailuo pattern above), download URL in `file.download_url`
- Music: same hex-encoded bytes pattern as TTS; non-blocking optional stage (shows amber "Skipped" state on failure or disable)

**Job cleanup:** Background task runs every 10 minutes by default (`AGENTCUT_CLEANUP_INTERVAL_SECONDS`), removing completed/failed jobs older than 1 hour (`AGENTCUT_JOB_TTL_SECONDS`) from memory and disk when no download holds the directory.

## Key Conventions

- Every agent module in `backend/agents/` exposes a `run()` function as its sole public interface
- All MiniMax API calls must check `data["base_resp"]["status_code"] != 0` before accessing response payload -- API returns HTTP 200 even on business errors (insufficient balance, rate limit, etc.)
- LLM agents (director, script) strip markdown code fences from responses before JSON parsing, with one automatic retry on invalid/non-object JSON
- Frontend uses relative API paths (`/api/...`). FastAPI `app.mount("/", StaticFiles(...))` must be registered after all API routes
- Generated media files go to `backend/output/` (gitignored). HTTP jobs each reserve their own `job_{id}/` directory atomically before rendering
- Environment: single `.env` file at project root with `MINIMAX_API_KEY`. Server refuses to start if missing
- Editor agent uses `-t` (not `-shortest`), `-stream_loop -1` with `amix duration=longest:normalize=0`, `-pix_fmt yuv420p`, and `-movflags +faststart` so BGM continues after narration ends and playback starts cleanly across browsers

## Mistakes Log

| Mistake | Fix |
|---------|-----|
| MiniMax API 余额不足时 `choices` 为空，取值抛 NoneType | 先检查 `base_resp.status_code != 0` 再取 `choices` |
| `app.mount("/", StaticFiles(...))` 拦截 API 路由 | 必须放在所有 `@app` 路由注册之后 |
| Hailuo video generation 是异步的，直接取结果会失败 | 必须 POST 创建任务 -> 轮询 query 接口 -> 下载文件，三步走 |
