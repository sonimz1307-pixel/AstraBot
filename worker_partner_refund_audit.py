"""Dedicated provider-refund evidence auditor for partner token purchases.

This worker is inert unless both PARTNER_REWARDS_MODE=tokens and
PARTNER_TOKEN_REFUND_AUDIT_ENABLED=1 are explicitly configured.
It refreshes evidence only; it never credits tokens, changes balances, or pays partners.
"""
from __future__ import annotations

import asyncio
import logging
import os

from app.services.partner_refund_evidence import refresh_due_partner_token_evidence


def _enabled() -> bool:
    return (
        os.getenv("PARTNER_REWARDS_MODE", "rub").strip().lower() == "tokens"
        and os.getenv("PARTNER_TOKEN_REFUND_AUDIT_ENABLED", "").strip().lower()
        in {"1", "true", "yes", "on"}
    )


async def main() -> None:
    if not _enabled():
        logging.info("Partner refund auditor is disabled; no provider calls will be made")
        return

    try:
        interval = int(os.getenv("PARTNER_TOKEN_REFUND_AUDIT_INTERVAL_SEC", "90"))
    except (TypeError, ValueError):
        interval = 90
    interval = max(30, min(interval, 300))

    while True:
        try:
            result = await refresh_due_partner_token_evidence(limit=100)
            logging.info(
                "Partner refund audit: checked=%s refreshed=%s failed=%s",
                result.get("checked", 0), result.get("refreshed", 0),
                result.get("failed", 0),
            )
        except Exception:
            logging.exception("Partner token refund audit batch failed")
        await asyncio.sleep(interval)


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper())
    asyncio.run(main())
