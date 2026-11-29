"""MiniMax JSON responses, chat completions and hex-encoded audio."""
from pathlib import Path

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


def chat_content(messages: list, max_tokens: int) -> str:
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
