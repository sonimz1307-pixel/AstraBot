"""Dedicated, fail-closed entrypoint for an isolated HappyWan staging worker.

Run from the AstraBot repository root. This process starts only the HappyWan
consumer; it does not start the shared media worker or any other model queues.
"""
from __future__ import annotations

import asyncio
import os
from urllib.parse import urlsplit

from happywan_config import happywan_worker_startup_allowed

_STAGING_CONFIRMATION = "I_CONFIRM_HAPPYWAN_STAGING_ONLY"


def validate_staging_environment(env=None) -> None:
    values = os.environ if env is None else env
    if not happywan_worker_startup_allowed(values):
        raise RuntimeError(
            "HappyWan staging worker is disabled: require HAPPYWAN_WORKER_ENABLED=true, "
            "HAPPYWAN_STAGING_MODE=true, explicit staging confirmation, matching staging "
            "Supabase host, and either loopback REDIS_URL or a remote Redis hostname exactly "
            "matching HAPPYWAN_STAGING_REDIS_HOST."
        )

    supabase_url = str(values.get("SUPABASE_URL") or "").strip()
    try:
        parsed = urlsplit(supabase_url)
        supabase_host = (parsed.hostname or "").lower()
    except ValueError as exc:
        raise RuntimeError("Invalid staging SUPABASE_URL") from exc
    if parsed.scheme not in {"http", "https"} or not supabase_host:
        raise RuntimeError("A valid staging SUPABASE_URL is required.")

    expected_host = str(values.get("HAPPYWAN_STAGING_SUPABASE_HOST") or "").strip().lower()
    if not expected_host or supabase_host != expected_host:
        raise RuntimeError(
            "SUPABASE_URL host must exactly match HAPPYWAN_STAGING_SUPABASE_HOST."
        )
    if values.get("HAPPYWAN_STAGING_CONFIRMATION") != _STAGING_CONFIRMATION:
        raise RuntimeError("Explicit staging database confirmation is required.")
    if not str(values.get("SUPABASE_SERVICE_KEY") or "").strip():
        raise RuntimeError("Staging SUPABASE_SERVICE_KEY is missing.")
    if not any(
        str(values.get(key) or "").strip()
        for key in ("KIE_API_TOKEN", "KIE_API_KEY", "KIE_AI_API_KEY")
    ):
        raise RuntimeError("KIE API credentials are missing.")


async def main() -> None:
    validate_staging_environment()
    # Keep this staging entrypoint non-billable. A real provider smoke test
    # requires a separate explicit decision and must not be enabled here.
    from happywan_kie import HAPPYWAN_GENERATION_ENABLED
    if HAPPYWAN_GENERATION_ENABLED:
        raise RuntimeError("Staging entrypoint refuses to run while provider submissions are enabled.")

    # Deferred import: no HappyWan worker or Redis clients are loaded until
    # all staging-only and no-provider-submission checks have passed.
    from happywan_worker import run_happywan_worker

    await run_happywan_worker()


if __name__ == "__main__":
    asyncio.run(main())
