"""MiniMax JSON responses, chat completions and hex-encoded audio."""
import json
from pathlib import Path
from typing import Callable

import requests

from backend.config import MINIMAX_BASE_URL, REQUEST_TIMEOUT, api_session


def request_json(method: str, endpoint: str, *, operation: str = "API",
                 timeout: float = REQUEST_TIMEOUT, **kwargs) -> dict:
    response = api_session.request(
        method, f"{MINIMAX_BASE_URL}/{endpoint}", timeout=timeout, **kwargs,
    )
    response.raise_for_status()
    data = response.json()
    base_resp = data.get("base_resp") or {}
    code = base_resp.get("status_code", 0)
    if code != 0:
        message = base_resp.get("status_msg", "unknown")
        raise RuntimeError(f"MiniMax {operation} error: {message} (code {code})")
    return data


def _chat_content(messages: list, max_tokens: int) -> str:
    data = request_json("POST", "text/chatcompletion_v2", json={
        "model": "MiniMax-M1",
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": max_tokens,
    })
    choices = data.get("choices") or []
    if choices:
        content = (choices[0].get("message") or {}).get("content")
        if content:
            return content
    raise RuntimeError("MiniMax API returned empty response")


def chat_json(messages: list, max_tokens: int, strip_fences: Callable[[str], str]):
    content = _chat_content(messages, max_tokens)
    try:
        return json.loads(strip_fences(content))
    except json.JSONDecodeError:
        retry = [
            *messages, {"role": "assistant", "content": content},
            {"role": "user", "content": "Your response was not valid JSON. Please return ONLY valid JSON with no markdown or extra text."},
        ]
        return json.loads(strip_fences(_chat_content(retry, max_tokens)))


def write_audio(endpoint: str, payload: dict, path: str, operation: str) -> str:
    data = request_json("POST", endpoint, json=payload, operation=operation)
    audio = (data.get("data") or {}).get("audio")
    if audio is None:
        raise RuntimeError(f"{operation} failed: missing audio in MiniMax response")
    audio_bytes = bytes.fromhex(audio)
    if not audio_bytes:
        raise RuntimeError(f"{operation} failed: empty audio in MiniMax response")
    Path(path).write_bytes(audio_bytes)
    return path


def retrieve_file(file_id: str, path: str) -> str:
    """Resolve file metadata with the API session and fetch the signed URL separately."""
    data = request_json("GET", "files/retrieve", params={"file_id": file_id})
    response = requests.get(data["file"]["download_url"], timeout=REQUEST_TIMEOUT)
    if not response.ok:
        raise RuntimeError(f"Video download failed: HTTP {response.status_code}")
    if not response.content:
        raise RuntimeError("Video download failed: empty response")
    Path(path).write_bytes(response.content)
    return path
