"""Isolated staging runner for Telegram AI chat Redis Streams only.

This entrypoint fails closed unless Redis and Supabase resolve to the explicitly
configured staging hosts and all Telegram AI chat queues use the staging prefix.
It intentionally does not start workspace, partner-events, broadcast, media, or
generation workers.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any
from urllib.parse import urlsplit


STAGING_QUEUE_PREFIX = "nabex_stage_tg_chat_"
_QUEUE_ENV = {
    "openai": "TG_CHAT_OPENAI_QUEUE_NAME",
    "claude": "TG_CHAT_CLAUDE_QUEUE_NAME",
    "fable": "TG_CHAT_FABLE_QUEUE_NAME",
}


def _matches_host(url_value: str, expected_host: str, schemes: set[str]) -> bool:
    expected = str(expected_host or "").strip().lower()
    try:
        parsed = urlsplit(str(url_value or "").strip())
        return bool(expected) and parsed.scheme in schemes and parsed.hostname == expected
    except ValueError:
        return False


def validate_staging_environment(env: dict[str, str] | None = None) -> dict[str, str]:
    values = os.environ if env is None else env

    if not _matches_host(
        values.get("REDIS_URL", ""),
        values.get("NABEX_STAGING_REDIS_HOST", ""),
        {"redis", "rediss"},
    ):
        raise RuntimeError(
            "Telegram staging worker refused to start: REDIS_URL must match NABEX_STAGING_REDIS_HOST."
        )

    expected_supabase_host = values.get("NABEX_STAGING_SUPABASE_HOST", "")
    if not _matches_host(
        values.get("SUPABASE_URL", ""),
        expected_supabase_host,
        {"https"},
    ):
        raise RuntimeError(
            "Telegram staging worker refused to start: SUPABASE_URL must match NABEX_STAGING_SUPABASE_HOST."
        )

    fallback_url = str(values.get("CHAT_SUPABASE_FALLBACK_URL", "") or "").strip()
    if fallback_url and not _matches_host(fallback_url, expected_supabase_host, {"https"}):
        raise RuntimeError(
            "Telegram staging worker refused to start: CHAT_SUPABASE_FALLBACK_URL must be empty or match the staging Supabase host."
        )

    queue_names: dict[str, str] = {}
    for model, env_key in _QUEUE_ENV.items():
        queue_name = str(values.get(env_key, "") or "").strip()
        if not queue_name.startswith(STAGING_QUEUE_PREFIX):
            raise RuntimeError(
                f"Telegram staging worker refused to start: {env_key} must use the {STAGING_QUEUE_PREFIX} prefix."
            )
        queue_names[model] = queue_name

    if len(set(queue_names.values())) != len(_QUEUE_ENV):
        raise RuntimeError("Telegram staging worker refused to start: staging queue names must be unique.")

    return queue_names


def build_queue_specs(worker_chat: Any) -> list[tuple[str, int]]:
    """Return only the three Telegram AI chat reliable queues."""
    return [
        (worker_chat.TG_CHAT_OPENAI_QUEUE_NAME, max(1, int(worker_chat.TG_CHAT_OPENAI_CONCURRENCY))),
        (worker_chat.TG_CHAT_CLAUDE_QUEUE_NAME, max(1, int(worker_chat.TG_CHAT_CLAUDE_CONCURRENCY))),
        (worker_chat.TG_CHAT_FABLE_QUEUE_NAME, max(1, int(worker_chat.TG_CHAT_FABLE_CONCURRENCY))),
    ]


async def main() -> None:
    expected_queues = validate_staging_environment()

    # Import the application worker only after target isolation has passed.
    import worker_chat

    specs = build_queue_specs(worker_chat)
    actual_queues = {
        "openai": specs[0][0],
        "claude": specs[1][0],
        "fable": specs[2][0],
    }
    if actual_queues != expected_queues:
        raise RuntimeError("Telegram staging worker queue configuration changed after validation.")

    print(
        "[telegram_chat_staging_worker] started "
        f"reliable_queues={list(actual_queues.values())}",
        flush=True,
    )
    await asyncio.gather(
        *(
            worker_chat._tg_chat_reliable_worker_slot(queue_name, slot)
            for queue_name, concurrency in specs
            for slot in range(concurrency)
        )
    )


if __name__ == "__main__":
    # Validate before importing application modules or opening any connections.
    validate_staging_environment()
    from app.services.supabase_fallback import supabase_connection_fallback

    with supabase_connection_fallback(
        os.getenv("SUPABASE_URL", ""),
        os.getenv("CHAT_SUPABASE_FALLBACK_URL", ""),
        worker="telegram_chat_staging",
    ):
        asyncio.run(main())
