"""Run only the reliable partner-events consumer.

This entrypoint is intended for isolated staging verification. It deliberately
does not start the workspace chat, Telegram chat, broadcast, or media workers.
"""
import asyncio

from worker_chat import _partner_events_worker_slot


async def main() -> None:
    await _partner_events_worker_slot(0)


if __name__ == "__main__":
    asyncio.run(main())
