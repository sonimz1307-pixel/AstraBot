"""Shared HappyWan queue settings for NABEX and AstraBot."""
import os
from urllib.parse import urlsplit

HAPPYWAN_QUEUE_NAME = (os.getenv("HAPPYWAN_QUEUE_NAME", "happywan") or "happywan").strip() or "happywan"
HAPPYWAN_WORKER_ENABLED = (os.getenv("HAPPYWAN_WORKER_ENABLED", "false") or "false").strip().lower() in {"1", "true", "yes", "on"}
HAPPYWAN_CONCURRENCY = max(1, int(os.getenv("HAPPYWAN_CONCURRENCY", "1") or "1"))
HAPPYWAN_RELIABLE_STALE_SEC = max(120, int(os.getenv("HAPPYWAN_RELIABLE_STALE_SEC", "300") or "300"))
HAPPYWAN_RELIABLE_TOUCH_SEC = max(15, int(os.getenv("HAPPYWAN_RELIABLE_TOUCH_SEC", "60") or "60"))
HAPPYWAN_ORPHAN_GRACE_SEC = max(300, int(os.getenv("HAPPYWAN_ORPHAN_GRACE_SEC", "900") or "900"))

_STAGING_CONFIRMATION = "I_CONFIRM_HAPPYWAN_STAGING_ONLY"
_LOOPBACK_REDIS_HOSTS = {"127.0.0.1", "localhost", "::1"}
# Known Render Production Key Value resource (astrabot-queue). Never allow it
# even if someone accidentally copies its hostname into the staging allowlist.
_PRODUCTION_REDIS_HOST_MARKERS = ("red-d6hlu6tm5p6s73bm7910",)


def _env_enabled(value: str) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _url_host(value: str, schemes: set[str]) -> str:
    try:
        parsed = urlsplit(str(value or "").strip())
        if parsed.scheme.lower() not in schemes or not parsed.hostname:
            return ""
        return parsed.hostname.lower().rstrip(".")
    except ValueError:
        return ""


def _is_known_production_redis_host(host: str) -> bool:
    normalized = str(host or "").strip().lower()
    return any(marker in normalized for marker in _PRODUCTION_REDIS_HOST_MARKERS)


def happywan_queue_redis_url_allowed(env=None) -> bool:
    """In staging mode, fail closed unless HappyWan Redis is loopback or exactly allowlisted."""
    values = os.environ if env is None else env
    if not _env_enabled(values.get("HAPPYWAN_STAGING_MODE")):
        return True
    if values.get("HAPPYWAN_STAGING_CONFIRMATION") != _STAGING_CONFIRMATION:
        return False

    redis_url = values.get("HAPPYWAN_REDIS_URL") or values.get("REDIS_URL")
    redis_host = _url_host(redis_url, {"redis", "rediss"})
    if not redis_host or _is_known_production_redis_host(redis_host):
        return False
    if redis_host in _LOOPBACK_REDIS_HOSTS:
        return True

    expected_redis_host = str(values.get("HAPPYWAN_STAGING_REDIS_HOST") or "").strip().lower().rstrip(".")
    return bool(expected_redis_host and redis_host == expected_redis_host)


def happywan_worker_startup_allowed(env=None) -> bool:
    """Fail closed; allow loopback staging Redis or an exact allowlisted staging Redis host."""
    values = os.environ if env is None else env
    if not _env_enabled(values.get("HAPPYWAN_WORKER_ENABLED")):
        return False
    if not _env_enabled(values.get("HAPPYWAN_STAGING_MODE")):
        return False
    if values.get("HAPPYWAN_STAGING_CONFIRMATION") != _STAGING_CONFIRMATION:
        return False

    supabase_host = _url_host(values.get("SUPABASE_URL"), {"http", "https"})
    expected_supabase_host = str(values.get("HAPPYWAN_STAGING_SUPABASE_HOST") or "").strip().lower().rstrip(".")
    if not supabase_host or not expected_supabase_host or supabase_host != expected_supabase_host:
        return False
    if not str(values.get("SUPABASE_SERVICE_KEY") or "").strip():
        return False
    if not any(
        str(values.get(key) or "").strip()
        for key in ("KIE_API_TOKEN", "KIE_API_KEY", "KIE_AI_API_KEY")
    ):
        return False

    return happywan_queue_redis_url_allowed(values)
