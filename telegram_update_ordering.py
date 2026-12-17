"""Offline prototype: bounded, ordered handling of independent Telegram actors.

This module is deliberately NOT connected to the webhook, Redis consumer or
billing handlers. Its caller must identify genuinely independent actors and
provide a finite batch in ingress order. An unknown actor is a global barrier.
It proves only in-process ordering; durable state, retry ordering, leases and
external side-effect idempotency are separate release prerequisites.
"""
import asyncio
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, List, Optional, Sequence


@dataclass(frozen=True)
class OrderedUpdate:
    actor_id: Optional[int]
    payload: Any


async def run_ordered_batch(
    updates: Sequence[OrderedUpdate],
    handle: Callable[[Any], Awaitable[None]],
    *,
    concurrency: int = 2,
) -> List[str]:
    """Return one status per original item: success, failed or blocked.

    A failed item blocks subsequent items for its actor. A global barrier runs
    only if preceding items succeeded; if it fails or is blocked, all later
    items remain blocked. Cancellation propagates; no work is detached.
    The caller must retain failed/blocked items, not acknowledge them.
    """
    if not isinstance(concurrency, int) or not 1 <= concurrency <= 4:
        raise ValueError("concurrency must be an integer from 1 to 4")
    if len(updates) > 64:
        raise ValueError("prototype batch limit is 64")
    for item in updates:
        if item.actor_id is not None and (
            type(item.actor_id) is not int or item.actor_id <= 0
        ):
            raise ValueError("actor_id must be a positive integer or None")
    outcomes = ["blocked"] * len(updates)
    slots = asyncio.Semaphore(concurrency)

    async def execute(index: int) -> bool:
        async with slots:
            try:
                await handle(updates[index].payload)
            except Exception:
                outcomes[index] = "failed"
                return False
            outcomes[index] = "success"
            return True

    async def run_lane(indices: List[int]) -> None:
        for index in indices:
            if not await execute(index):
                break

    async def flush(indices: List[int]) -> None:
        lanes = {}
        for index in indices:
            lanes.setdefault(updates[index].actor_id, []).append(index)
        tasks = [asyncio.create_task(run_lane(lane)) for lane in lanes.values()]
        try:
            await asyncio.gather(*tasks)
        finally:
            # No detached handler tasks on cancellation or unexpected failure.
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    segment = []
    for index, item in enumerate(updates):
        if item.actor_id is not None:
            segment.append(index)
            continue
        await flush(segment)
        segment.clear()
        if any(outcome != "success" for outcome in outcomes[:index]):
            return outcomes
        if not await execute(index):
            return outcomes
    await flush(segment)
    return outcomes
