"""MiniMax JSON responses, chat completions and hex-encoded audio."""
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Callable, Protocol

import requests

from backend.config import MINIMAX_BASE_URL, REQUEST_TIMEOUT, get_api_session

_DOWNLOAD_CHUNK_SIZE = 65536


def _response_snippet(response: requests.Response, limit: int = 300) -> str:
    text = (response.text or "").strip().replace("\r", " ").replace("\n", " ")
    if len(text) > limit:
        return text[:limit] + "..."
    return text or response.reason or "empty body"


class _BinaryWriter(Protocol):
    def write(self, data: bytes, /) -> int: ...


def _write_atomic(path: str, write_body: Callable[[_BinaryWriter], int]) -> str:
    target = Path(path)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=target.parent, prefix=f".{target.name}.", suffix=".tmp", delete=False,
        ) as handle:
            tmp_path = handle.name
            written = write_body(handle)
        if written <= 0:
            raise ValueError("empty payload")
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return path


def request_json(method: str, endpoint: str, *, operation: str = "API",
                 timeout: float = REQUEST_TIMEOUT, **kwargs) -> dict:
    response = get_api_session().request(
        method, f"{MINIMAX_BASE_URL}/{endpoint}", timeout=timeout, **kwargs,
    )
    if not response.ok:
        raise requests.HTTPError(
            f"MiniMax {operation} HTTP {response.status_code}: {_response_snippet(response)}",
            response=response,
        )
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError(
            f"MiniMax {operation} returned invalid JSON (HTTP {response.status_code})"
        ) from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"MiniMax {operation} returned unexpected JSON payload")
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


def chat_json(messages: list, max_tokens: int, strip_fences: Callable[[str], str]) -> Any:
    content = _chat_content(messages, max_tokens)
    try:
        parsed = json.loads(strip_fences(content))
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    retry = [
        *messages, {"role": "assistant", "content": content},
        {"role": "user", "content": "Your response was not a valid JSON object. Please return ONLY a valid JSON object with no markdown or extra text."},
    ]
    parsed = json.loads(strip_fences(_chat_content(retry, max_tokens)))
    if not isinstance(parsed, dict):
        raise RuntimeError("MiniMax API returned non-object JSON")
    return parsed


def write_audio(endpoint: str, payload: dict, path: str, operation: str) -> str:
    data = request_json("POST", endpoint, json=payload, operation=operation)
    audio = (data.get("data") or {}).get("audio")
    if not isinstance(audio, str):
        raise RuntimeError(f"{operation} failed: missing audio in MiniMax response")
    try:
        audio_bytes = bytes.fromhex(audio)
    except ValueError as exc:
        raise RuntimeError(f"{operation} failed: invalid hex audio in MiniMax response") from exc
    if not audio_bytes:
        raise RuntimeError(f"{operation} failed: empty audio in MiniMax response")

    def write_body(handle) -> int:
        handle.write(audio_bytes)
        return len(audio_bytes)

    return _write_atomic(path, write_body)


def retrieve_file(file_id: str, path: str) -> str:
    """Resolve file metadata with the API session and fetch the signed URL separately."""
    data = request_json("GET", "files/retrieve", params={"file_id": file_id})
    download_url = (data.get("file") or {}).get("download_url")
    if not isinstance(download_url, str) or not download_url:
        raise RuntimeError("Video download failed: missing download_url")

    response = requests.get(download_url, timeout=REQUEST_TIMEOUT, stream=True)
    try:
        if not response.ok:
            raise RuntimeError(f"Video download failed: HTTP {response.status_code}")

        def write_body(handle: _BinaryWriter) -> int:
            total = 0
            if response.raw is not None:
                for chunk in response.iter_content(chunk_size=_DOWNLOAD_CHUNK_SIZE):
                    if chunk:
                        handle.write(chunk)
                        total += len(chunk)
            else:
                body = response.content
                if body:
                    handle.write(body)
                    total = len(body)
            return total

        try:
            return _write_atomic(path, write_body)
        except ValueError as exc:
            raise RuntimeError("Video download failed: empty response") from exc
    finally:
        if response.raw is not None:
            response.close()
