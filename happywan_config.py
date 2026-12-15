"""Shared HappyWan queue settings for NABEX and AstraBot."""
import os
from urllib.parse import urlsplit

HAPPYWAN_QUEUE_NAME = (os.getenv("HAPPYWAN_QUEUE_NAME", "happywan") or "happywan").strip() or "happywan"
HAPPYWAN_WORKER_ENABLED = (os.getenv("HAPPYWAN_WORKER_ENABLED", "false") or "false").strip().lower() in {"1", "true", "yes", "on"}
HAPPYWAN_CONCURRENCY = max(1, int(os.getenv("HAPPYWAN_CONCURRENCY", "1") or "1"))
HAPPYWAN_RELIABLE_STALE_SEC = max(120, int(os.getenv("HAPPYWAN_RELIABLE_STALE_SEC", "300") or "300"))
HAPPYWAN_RELIABLE_TOUCH_SEC = max(15, int(os.getenv("HAPPYWAN_RELIABLE_TOUCH_SEC", "60") or "60"))
HAPPYWAN_ORPHAN_GRACE_SEC = max(300, int(os.getenv("HAPPYWAN_ORPHAN_GRACE_SEC", "900") or "900"))


def _env_enabled(value: str) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def happywan_worker_startup_allowed(env=None) -> bool:
    """Fail closed unless explicitly enabled on a process with local staging Redis."""
    values = os.environ if env is None else env
    if not _env_enabled(values.get("HAPPYWAN_WORKER_ENABLED")):
        return False
    if not _env_enabled(values.get("HAPPYWAN_STAGING_MODE")):
        return False
    redis_url = str(values.get("REDIS_URL") or "").strip()
    try:
        redis_host = (urlsplit(redis_url).hostname or "").lower()
    except ValueError:
        return False
    return redis_host in {"127.0.0.1", "localhost", "::1"}
