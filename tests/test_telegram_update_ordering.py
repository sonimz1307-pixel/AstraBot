"""Synthetic scheduling tests: no Redis, Telegram, payments or provider calls."""
import asyncio
import unittest

from telegram_update_ordering import OrderedUpdate, run_ordered_batch


class OrderedUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_actors_preserve_per_actor_order(self):
        started = asyncio.Event()
        second_actor = asyncio.Event()
        events = []

        async def handler(payload):
            events.append(("start", payload))
            if payload == "a1":
                started.set()
                await asyncio.wait_for(second_actor.wait(), timeout=2)
            elif payload == "b1":
                await asyncio.wait_for(started.wait(), timeout=2)
                second_actor.set()
            events.append(("end", payload))

        result = await run_ordered_batch([
            OrderedUpdate(1, "a1"), OrderedUpdate(1, "a2"),
            OrderedUpdate(2, "b1"), OrderedUpdate(2, "b2"),
        ], handler, concurrency=2)
        self.assertEqual(result, ["success"] * 4)
        self.assertLess(events.index(("start", "b1")), events.index(("end", "a1")))
        self.assertLess(events.index(("end", "a1")), events.index(("start", "a2")))
        self.assertLess(events.index(("end", "b1")), events.index(("start", "b2")))

    async def test_concurrency_is_bounded(self):
        active = 0
        peak = 0

        async def handler(payload):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1

        result = await run_ordered_batch(
            [OrderedUpdate(i, i) for i in range(1, 21)], handler, concurrency=3,
        )
        self.assertEqual(result, ["success"] * 20)
        self.assertEqual(peak, 3)

    async def test_unknown_actor_is_global_barrier(self):
        done = set()

        async def handler(payload):
            if payload == "barrier":
                self.assertEqual(done, {"a", "b"})
            elif payload == "after":
                self.assertIn("barrier", done)
            await asyncio.sleep(0)
            done.add(payload)

        result = await run_ordered_batch([
            OrderedUpdate(1, "a"), OrderedUpdate(2, "b"),
            OrderedUpdate(None, "barrier"), OrderedUpdate(1, "after"),
        ], handler)
        self.assertEqual(result, ["success"] * 4)

    async def test_failed_actor_does_not_run_later_items(self):
        seen = []

        async def handler(payload):
            seen.append(payload)
            if payload == "fail":
                raise RuntimeError("synthetic")

        result = await run_ordered_batch([
            OrderedUpdate(1, "fail"), OrderedUpdate(1, "blocked"),
            OrderedUpdate(2, "other"),
        ], handler)
        self.assertEqual(result, ["failed", "blocked", "success"])
        self.assertNotIn("blocked", seen)

    async def test_barrier_blocks_after_previous_failure(self):
        seen = []

        async def handler(payload):
            seen.append(payload)
            raise RuntimeError("synthetic")

        result = await run_ordered_batch([
            OrderedUpdate(1, "fail"), OrderedUpdate(None, "barrier"),
            OrderedUpdate(2, "after"),
        ], handler)
        self.assertEqual(result, ["failed", "blocked", "blocked"])
        self.assertEqual(seen, ["fail"])

    async def test_failed_barrier_blocks_all_later_items(self):
        seen = []

        async def handler(payload):
            seen.append(payload)
            if payload == "barrier":
                raise RuntimeError("synthetic")

        result = await run_ordered_batch([
            OrderedUpdate(1, "first"), OrderedUpdate(None, "barrier"),
            OrderedUpdate(2, "after"),
        ], handler)
        self.assertEqual(result, ["success", "failed", "blocked"])
        self.assertEqual(seen, ["first", "barrier"])

    async def test_cancellation_leaves_no_detached_tasks(self):
        started = asyncio.Event()
        closed = asyncio.Event()

        async def handler(payload):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()

        task = asyncio.create_task(run_ordered_batch([OrderedUpdate(1, "a")], handler))
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(closed.is_set())

    async def test_invalid_bounds_rejected_before_execution(self):
        async def handler(payload):
            self.fail("invalid inputs must not execute")

        for concurrency in (0, 5):
            with self.assertRaises(ValueError):
                await run_ordered_batch([OrderedUpdate(1, "a")], handler, concurrency=concurrency)
        with self.assertRaises(ValueError):
            await run_ordered_batch([OrderedUpdate(0, "a")], handler)
        with self.assertRaises(ValueError):
            await run_ordered_batch([OrderedUpdate(1, "a")] * 65, handler)


if __name__ == "__main__":
    unittest.main()
