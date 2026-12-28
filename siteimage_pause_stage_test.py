"""Staging acceptance using the SiteImage Redis and SQL consumer loops and fake delivery."""
import asyncio
from collections import Counter, deque
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

from siteimage_pause import SiteImagePause


async def check():
    import worker_workspace_image as image
    import worker_trends
    from app.services import trend_model_consumer as trends

    # A poll already sent to Redis or SQL may return after the pause request.
    for source in ("redis", "sql"):
        gate = SiteImagePause()
        returning = asyncio.Event()
        async def outstanding_claim():
            await returning.wait()
            return {"id": "in-flight"}
        pending = asyncio.create_task(gate.receive(source, outstanding_claim))
        await asyncio.sleep(0)
        assert gate.command("pause")["claiming"][source] == 1
        assert not gate.command("status")["drained"]
        returning.set()
        await pending
        assert gate.active[source] == 1 and not gate.command("status")["drained"]
        gate.finished(source)
        assert gate.command("status")["drained"]

    control = SiteImagePause()
    waiting = {source: deque([source + "-1"]) for source in ("redis", "sql")}
    accepted = []
    delivered = Counter()
    terminal = set()
    finish = asyncio.Event()

    def claim(source):
        if waiting[source]:
            job_id = waiting[source].popleft()
            accepted.append(job_id)
            return {"id": job_id}

    async def pop(**kwargs):
        await asyncio.sleep(.01)
        return claim("redis")

    async def deliver(job, *args, **kwargs):
        await finish.wait()
        delivered[job["id"]] += 1

    class Rows:
        def select(self, _):
            return self

        def in_(self, _, ids):
            self.ids = ids
            return self

        def execute(self):
            return SimpleNamespace(data=[dict(id=i, status="completed") for i in self.ids if i in terminal])

    async def until(predicate):
        async with asyncio.timeout(8):
            while not predicate():
                await asyncio.sleep(.01)

    with ExitStack() as mocks:
        def replace(obj, name, value):
            mocks.enter_context(patch.object(obj, name, value))

        replace(image, "siteimage_pause", control)
        replace(image, "dequeue_job", pop)
        replace(trends.finance, "touch_model_worker", lambda *a: {"shared_workers_enabled": True})
        replace(trends.finance, "claim_model_run", lambda **kw: claim("sql"))
        replace(trends.finance, "_client", lambda: SimpleNamespace(table=lambda _: Rows()))
        replace(worker_trends, "_with_lease", deliver)
        replace(worker_trends, "POLL_SECONDS", .02)
        replace(worker_trends, "LEASE_SECONDS", 120)
        tasks = [
            asyncio.create_task(image._consume_queue(queue_name="stub", sem=asyncio.Semaphore(1),
                                processor=deliver, queue_label="stub")),
            asyncio.create_task(trends.run_model_group("stub", ["seedream_5_pro"], asyncio.Semaphore(1), 1, pause=control))
        ]
        try:
            await until(lambda: sum(control.active.values()) == 2)
            assert not control.command("pause")["drained"]
            for source in waiting:
                waiting[source].append(source + "-2")
            finish.set()
            await until(lambda: control.active["sql_delivery"] == 1 and control.active["redis"] == 0)
            assert not control.command("status")["drained"]
            terminal.add("sql-1")
            await until(lambda: control.command("status")["drained"])
            assert sorted(accepted) == ["redis-1", "sql-1"]
            assert all(len(q) == 1 for q in waiting.values())
            control.command("resume")
            await until(lambda: len(delivered) == 4)
            terminal.add("sql-2")
            control.command("pause")
            await until(lambda: control.command("status")["drained"])
            assert sorted(accepted) == sorted(delivered) == ["redis-1", "redis-2", "sql-1", "sql-2"]
            assert set(delivered.values()) == {1}
            control.command("resume")
            print("[siteimage-drain] PASS redis=2 sql=2 duplicate=0 missing=0 delivery-confirmed", flush=True)
        finally:
            finish.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(check())
