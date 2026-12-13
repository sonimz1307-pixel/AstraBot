"""Fail-closed Nano Banana 3 activation gates shared by API and worker."""
import os
from collections.abc import Mapping


def _flag(value) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def generation_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Require both API and worker opt-ins; the staging kill switch wins."""
    env = os.environ if env is None else env
    return (
        _flag(env.get("NABEX_NB3_GENERATION_ENABLED"))
        and _flag(env.get("NABEX_NB3_WORKER_ENABLED"))
        and not _flag(env.get("NABEX_STAGING_GENERATION_DISABLED"))
    )


def telegram_generation_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Keep Telegram submission disabled until the worker is ready for Telegram jobs."""
    env = os.environ if env is None else env
    return generation_enabled(env) and _flag(env.get("NABEX_NB3_TELEGRAM_ENABLED"))


def worker_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Require the shared opt-ins and the worker's KIE, Redis, and DB wiring."""
    env = os.environ if env is None else env
    return (
        generation_enabled(env)
        and bool(str(env.get("KIE_API_TOKEN") or env.get("KIE_API_KEY") or "").strip())
        and bool(str(env.get("REDIS_URL") or "").strip())
        and bool(str(env.get("SUPABASE_URL") or "").strip())
        and bool(str(env.get("SUPABASE_SERVICE_ROLE_KEY") or env.get("SUPABASE_SERVICE_KEY") or "").strip())
    )
