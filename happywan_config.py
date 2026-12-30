"""Shared HappyWan queue settings and fail-closed environment policy."""
import os
from urllib.parse import urlsplit

HAPPYWAN_QUEUE_NAME = (os.getenv("HAPPYWAN_QUEUE_NAME", "happywan") or "happywan").strip() or "happywan"
HAPPYWAN_WORKER_ENABLED = (os.getenv("HAPPYWAN_WORKER_ENABLED", "false") or "false").strip().lower() in {"1", "true", "yes", "on"}
HAPPYWAN_CONCURRENCY = max(1, int(os.getenv("HAPPYWAN_CONCURRENCY", "1") or "1"))
HAPPYWAN_RELIABLE_STALE_SEC = max(120, int(os.getenv("HAPPYWAN_RELIABLE_STALE_SEC", "300") or "300"))
HAPPYWAN_RELIABLE_TOUCH_SEC = max(15, int(os.getenv("HAPPYWAN_RELIABLE_TOUCH_SEC", "60") or "60"))
HAPPYWAN_ORPHAN_GRACE_SEC = max(300, int(os.getenv("HAPPYWAN_ORPHAN_GRACE_SEC", "900") or "900"))
HAPPYWAN_STAGING_MOCK_QUEUE = "happywan-workspace-mock-staging"
WORKSPACE_STAGING_API_ORIGINS = frozenset({
    "https://nabex-backend-stage.onrender.com",
    "https://nabex-gpt-image26-backend-staging-fqw8.onrender.com",
})

_STAGING_CONFIRMATION = "I_CONFIRM_HAPPYWAN_STAGING_ONLY"
_PRODUCTION_CONFIRMATION = "I_CONFIRM_HAPPYWAN_PRODUCTION_ONLY"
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


def _has_worker_credentials(values, *, require_kie: bool = True) -> bool:
    return bool(
        any(
            str(values.get(key) or "").strip()
            for key in ("SUPABASE_SERVICE_KEY", "SUPABASE_SERVICE_ROLE_KEY")
        )
        and (not require_kie or any(
            str(values.get(key) or "").strip()
            for key in ("KIE_API_TOKEN", "KIE_API_KEY", "KIE_AI_API_KEY")
        ))
    )


def happywan_staging_queue_redis_url_allowed(env=None) -> bool:
    """Allow only the explicitly confirmed and isolated staging queue."""
    values = os.environ if env is None else env
    if not _env_enabled(values.get("HAPPYWAN_STAGING_MODE")):
        return False
    if _env_enabled(values.get("HAPPYWAN_PRODUCTION_MODE")):
        return False
    if values.get("HAPPYWAN_STAGING_CONFIRMATION") != _STAGING_CONFIRMATION:
        return False

    supabase_host = _url_host(values.get("SUPABASE_URL"), {"http", "https"})
    expected_supabase_host = str(values.get("HAPPYWAN_STAGING_SUPABASE_HOST") or "").strip().lower().rstrip(".")
    if not supabase_host or not expected_supabase_host or supabase_host != expected_supabase_host:
        return False

    redis_url = values.get("HAPPYWAN_REDIS_URL") or values.get("REDIS_URL")
    redis_host = _url_host(redis_url, {"redis", "rediss"})
    if not redis_host or _is_known_production_redis_host(redis_host):
        return False
    if redis_host in _LOOPBACK_REDIS_HOSTS:
        return True

    expected_redis_host = str(values.get("HAPPYWAN_STAGING_REDIS_HOST") or "").strip().lower().rstrip(".")
    return bool(expected_redis_host and redis_host == expected_redis_host)


def _production_queue_environment_allowed(values) -> bool:
    if not _env_enabled(values.get("HAPPYWAN_PRODUCTION_MODE")):
        return False
    if _env_enabled(values.get("HAPPYWAN_STAGING_MODE")):
        return False
    if values.get("HAPPYWAN_PRODUCTION_CONFIRMATION") != _PRODUCTION_CONFIRMATION:
        return False

    supabase_host = _url_host(values.get("SUPABASE_URL"), {"http", "https"})
    expected_supabase_host = str(values.get("HAPPYWAN_PRODUCTION_SUPABASE_HOST") or "").strip().lower().rstrip(".")
    if not supabase_host or not expected_supabase_host or supabase_host != expected_supabase_host:
        return False
    staging_supabase_host = str(values.get("HAPPYWAN_STAGING_SUPABASE_HOST") or "").strip().lower().rstrip(".")
    if staging_supabase_host and supabase_host == staging_supabase_host:
        return False

    # Production must use the existing shared REDIS_URL. A dedicated override
    # is reserved for isolated staging and is rejected in Production.
    if str(values.get("HAPPYWAN_REDIS_URL") or "").strip():
        return False
    redis_host = _url_host(values.get("REDIS_URL"), {"redis", "rediss"})
    expected_redis_host = str(values.get("HAPPYWAN_PRODUCTION_REDIS_HOST") or "").strip().lower().rstrip(".")
    staging_redis_host = str(values.get("HAPPYWAN_STAGING_REDIS_HOST") or "").strip().lower().rstrip(".")
    if not redis_host or redis_host in _LOOPBACK_REDIS_HOSTS:
        return False
    if not expected_redis_host or redis_host != expected_redis_host:
        return False
    if staging_redis_host and redis_host == staging_redis_host:
        return False
    return True


def _staging_worker_environment_allowed(values) -> bool:
    if _uses_staging_mock_queue(values):
        return happywan_staging_mock_allowed(values) and _has_worker_credentials(values, require_kie=False)
    return (
        happywan_staging_queue_redis_url_allowed(values)
        and _has_worker_credentials(values)
    )


def _production_worker_environment_allowed(values) -> bool:
    return (
        _production_queue_environment_allowed(values)
        and _has_worker_credentials(values)
    )


def _uses_staging_mock_queue(values) -> bool:
    return str(values.get("HAPPYWAN_QUEUE_NAME") or "").strip() == HAPPYWAN_STAGING_MOCK_QUEUE


def happywan_staging_mock_allowed(env=None) -> bool:
    values = os.environ if env is None else env
    production_host = str(values.get("HAPPYWAN_PRODUCTION_SUPABASE_HOST") or "").strip().lower().rstrip(".")
    return (
        _uses_staging_mock_queue(values)
        and happywan_staging_queue_redis_url_allowed(values)
        and _url_host(values.get("SUPABASE_URL"), {"https"}) not in {"", production_host}
        and str(values.get("HAPPYWAN_STAGING_API_ORIGIN") or "").strip() in WORKSPACE_STAGING_API_ORIGINS
    )


def happywan_queue_redis_url_allowed(env=None) -> bool:
    """Allow producers only in explicitly confirmed staging or Production with exact host allowlists."""
    values = os.environ if env is None else env
    if _uses_staging_mock_queue(values):
        return happywan_staging_mock_allowed(values)
    if _env_enabled(values.get("HAPPYWAN_STAGING_MODE")):
        return happywan_staging_queue_redis_url_allowed(values)
    if _env_enabled(values.get("HAPPYWAN_PRODUCTION_MODE")):
        return _production_queue_environment_allowed(values)
    return False


def happywan_worker_startup_allowed(env=None) -> bool:
    """Require worker opt-in, provider credentials, and exact environment allowlists."""
    values = os.environ if env is None else env
    if not _env_enabled(values.get("HAPPYWAN_WORKER_ENABLED")):
        return False
    if _uses_staging_mock_queue(values) and not happywan_staging_mock_allowed(values):
        return False
    if _env_enabled(values.get("HAPPYWAN_STAGING_MODE")):
        return _staging_worker_environment_allowed(values)
    if _env_enabled(values.get("HAPPYWAN_PRODUCTION_MODE")):
        return _production_worker_environment_allowed(values)
    return False
