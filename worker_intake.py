
"""Process-local worker admission and delivery accounting."""
import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager

from siteimage_pause import SiteImagePause


class WorkerIntake(SiteImagePause):
    def __init__(self):
        super().__init__()
        self.redis_pending = defaultdict(dict)
        self.sql_pending = defaultdict(set)

    async def receive(self, source, read, *args, wait=True, **kwargs):
        if not wait and not self.open.is_set():
            return None
        return await super().receive(source, read, *args, **kwargs)

    @asynccontextmanager
    async def activity(self, source, *, admit=True):
        while admit and not self.open.is_set():
            await self.open.wait()
        self.active[source] += 1
        try:
            yield
        finally:
            self.finished(source)

    async def cycles(self, source):
        while True:
            async with self.activity(source):
                yield

    async def reliable(self, read, *, queue_name, **kwargs):
        job = await read(queue_name=queue_name, **kwargs)
        if job and job.get("_reliable_stream_id"):
            self.redis_pending[queue_name][job["_reliable_stream_id"]] = object()
        return job

    async def watch_pending(self):
        from queue_redis import get_redis, _reliable_group_name, _reliable_stream_key

        while True:
            for queue, ids in list(self.redis_pending.items()):
                for message_id, token in tuple(ids.items()):
                    try:
                        redis = await get_redis(queue)
                        pending = await redis.xpending_range(
                            _reliable_stream_key(queue), _reliable_group_name(queue),
                            min=message_id, max=message_id, count=1,
                        )
                    except Exception:
                        break
                    if not pending and ids.get(message_id) is token:
                        ids.pop(message_id)
            await asyncio.sleep(1)

    def command(self, command):
        state = super().command(command)
        state["redis_pending"] = {queue: len(ids) for queue, ids in self.redis_pending.items()}
        state["sql_pending"] = {source: len(ids) for source, ids in self.sql_pending.items()}
        state["drained"] = (state["drained"] and not any(state["redis_pending"].values())
                            and not any(state["sql_pending"].values()))
        return state
