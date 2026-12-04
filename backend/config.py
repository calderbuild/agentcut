"""Configuration and shared constants."""
import os
import sys
import threading
import requests
from requests.adapters import HTTPAdapter
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

MINIMAX_API_KEY = os.getenv("MINIMAX_API_KEY", "")
MINIMAX_BASE_URL = "https://api.minimax.io/v1"

HEADERS = {
    "Authorization": f"Bearer {MINIMAX_API_KEY}",
    "Content-Type": "application/json",
}

REQUEST_TIMEOUT = 120
_POOL_SIZE = 32


def _int_env(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, value)


CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv("AGENTCUT_CORS_ORIGINS", "*").split(",")
    if origin.strip()
] or ["*"]
MAX_CONCURRENT_JOBS = _int_env("AGENTCUT_MAX_CONCURRENT_JOBS", 0, minimum=0)
JOB_TTL_SECONDS = _int_env("AGENTCUT_JOB_TTL_SECONDS", 3600, minimum=1)
CLEANUP_INTERVAL_SECONDS = _int_env("AGENTCUT_CLEANUP_INTERVAL_SECONDS", 600, minimum=1)


def _create_api_session() -> requests.Session:
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=_POOL_SIZE, pool_maxsize=_POOL_SIZE)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(HEADERS)
    return session


# Kept for backwards compatibility; concurrent workers use per-thread sessions via get_api_session().
api_session = _create_api_session()
_thread_local = threading.local()


def get_api_session() -> requests.Session:
    """Return a thread-local Session configured with MiniMax auth headers and connection pool."""
    session = getattr(_thread_local, "api_session", None)
    if session is None:
        session = _create_api_session()
        _thread_local.api_session = session
    return session


def validate_config():
    """Validate required configuration at startup."""
    if not MINIMAX_API_KEY:
        import logging
        logging.getLogger("agentcut").error("MINIMAX_API_KEY not set. Copy .env.example to .env and add your key.")
        sys.exit(1)
