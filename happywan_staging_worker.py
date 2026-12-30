"""Dedicated fail-closed entrypoint for an isolated HappyWan staging worker.

The standard NABEX deployment starts this consumer inside the existing
worker_workspace_media.py process. This standalone entrypoint remains useful
for a separately isolated local staging process.
"""
from __future__ import annotations

import asyncio
import os
from urllib.parse import urlsplit

from happywan_config import happywan_staging_mock_allowed, happywan_worker_startup_allowed

_STAGING_CONFIRMATION = "I_CONFIRM_HAPPYWAN_STAGING_ONLY"


def validate_staging_environment(env=None) -> None:
    values = os.environ if env is None else env
    if str(values.get("HAPPYWAN_WORKER_ENABLED") or "").strip().lower() not in {"1", "true", "yes", "on"}:
        raise RuntimeError("HappyWan staging worker requires HAPPYWAN_WORKER_ENABLED=true.")
    if str(values.get("HAPPYWAN_STAGING_MODE") or "").strip().lower() not in {"1", "true", "yes", "on"}:
        raise RuntimeError("HappyWan staging worker requires HAPPYWAN_STAGING_MODE=true.")
    if values.get("HAPPYWAN_STAGING_CONFIRMATION") != _STAGING_CONFIRMATION:
        raise RuntimeError("Explicit staging database confirmation is required.")

    supabase_url = str(values.get("SUPABASE_URL") or "").strip()
    try:
        parsed = urlsplit(supabase_url)
        supabase_host = (parsed.hostname or "").lower()
    except ValueError as exc:
        raise RuntimeError("Invalid staging SUPABASE_URL") from exc
    if parsed.scheme not in {"http", "https"} or not supabase_host:
        raise RuntimeError("A valid staging SUPABASE_URL is required.")

    expected_host = str(values.get("HAPPYWAN_STAGING_SUPABASE_HOST") or "").strip().lower().rstrip(".")
    if not expected_host or supabase_host != expected_host:
        raise RuntimeError(
            "SUPABASE_URL host must exactly match HAPPYWAN_STAGING_SUPABASE_HOST."
        )
    if not str(values.get("SUPABASE_SERVICE_KEY") or "").strip():
        raise RuntimeError("Staging SUPABASE_SERVICE_KEY is missing.")
    if not happywan_staging_mock_allowed(values) and not any(
        str(values.get(key) or "").strip()
        for key in ("KIE_API_TOKEN", "KIE_API_KEY", "KIE_AI_API_KEY")
    ):
        raise RuntimeError("KIE API credentials are missing.")

    if not happywan_worker_startup_allowed(values):
        raise RuntimeError(
            "HappyWan staging worker is disabled: loopback REDIS_URL is allowed, or a "
            "remote Redis hostname must exactly match HAPPYWAN_STAGING_REDIS_HOST; known "
            "Production Redis is denied."
        )


async def main() -> None:
    validate_staging_environment()
    # Keep this staging entrypoint non-billable. A real provider smoke test
    # requires a separate explicit decision and must not be enabled here.
    from happywan_kie import HAPPYWAN_GENERATION_ENABLED
    if HAPPYWAN_GENERATION_ENABLED and not happywan_staging_mock_allowed():
        raise RuntimeError("Staging entrypoint refuses to run while provider submissions are enabled.")

    # Deferred import: no HappyWan worker or Redis clients are loaded until
    # all staging-only and no-provider-submission checks have passed.
    from happywan_worker import run_happywan_worker

    # Do not run the recovery reconciler during the first isolated Timeweb
    # smoke test: it can settle old staging charges. Recovery is already
    # covered by the offline CI suite and remains enabled in the normal worker.
    await run_happywan_worker(enable_recovery=False)


if __name__ == "__main__":
    asyncio.run(main())
