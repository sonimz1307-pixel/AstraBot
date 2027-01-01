"""Maintenance admission and delivery accounting for a single Redactor process."""
import asyncio
from collections import defaultdict
import logging

from queue_redis import (
    _reliable_group_name,
    _reliable_stream_key,
    dequeue_reliable_job,
    get_redis,
    touch_reliable_job,
)

from siteimage_pause import SiteImagePause, request

LOG = logging.getLogger(__name__)


class RedactorPause(SiteImagePause):
    def __init__(self):
        super().__init__()
        self.pending = defaultdict(dict)
        self.delivery = defaultdict(set)

    def command(self, command):
        state = super().command(command)
        pending = {name: len(jobs) for name, jobs in self.pending.items()}
        delivery = {name: len(ids) for name, ids in self.delivery.items()}
        state.update(redis_pending=pending, delivery=delivery)
        state["drained"] = state["drained"] and not any(pending.values()) and not any(delivery.values())
        return state

    async def handle(self, source, handler, job, *args):
        try:
            await handler(job, *args)
        finally:
            if source == "redis_kling":
                self.watch_workspace(job)
            self.finished(source)

    def watch_workspace(self, job):
        if job.get("origin") == "workspace" and job.get("generation_id"):
            self.delivery["workspace"].add(str(job["generation_id"]))

    async def watch_delivery(self, source, table, client, interval=5):
        outstanding = self.delivery[source]

        def read_terminal(ids):
            result = set()
            db = client()
            for start in range(0, len(ids), 100):
                rows = db.table(table).select("id,status").in_("id", ids[start:start + 100]).execute().data
                result.update(str(row["id"]) for row in rows
                              if row["status"] in {"completed", "failed", "cancelled", "refunded"})
            return result

        while True:
            if outstanding:
                try:
                    outstanding.difference_update(await asyncio.to_thread(read_terminal, list(outstanding)))
                except Exception as exc:
                    LOG.warning("Redactor delivery status unavailable source=%s error=%s", source, type(exc).__name__)
            await asyncio.sleep(interval)

    async def _redis_entry_pending(self, queue_name, message_id):
        redis = await get_redis(queue_name)
        return bool(await redis.xpending_range(
            _reliable_stream_key(queue_name), _reliable_group_name(queue_name),
            min=message_id, max=message_id, count=1,
        ))

    async def watch_redis_completions(self, source, queue_name):
        # Another instance can settle a recovered entry. Drop the local record
        # only after Redis confirms it, and only if it has not been taken again.
        pending = self.pending[source]
        while True:
            for message_id, entry in list(pending.items()):
                try:
                    completed = not await self._redis_entry_pending(queue_name, message_id)
                except Exception as exc:
                    LOG.warning("Redactor pending status unavailable source=%s error=%s", source, type(exc).__name__)
                    break
                if completed and pending.get(message_id) is entry:
                    self.watch_workspace(entry[0])
                    pending.pop(message_id)
            await asyncio.sleep(10)

    async def receive_reliable(self, source, *, queue_name, consumer_name, stale_after_sec):
        pending = self.pending[source]
        loop = asyncio.get_running_loop()
        while True:
            if self.open.is_set():
                job = await self.receive(
                    source, dequeue_reliable_job, wait=False,
                    queue_name=queue_name, consumer_name=consumer_name, stale_after_sec=stale_after_sec,
                )
                if job:
                    pending.pop(job["_reliable_stream_id"], None)
                return job

            ready = next(((msg, job) for msg, (job, retry_at) in pending.items() if retry_at <= loop.time()), None)
            if ready is None:
                try:
                    await asyncio.wait_for(self.open.wait(), timeout=1)
                except TimeoutError:
                    pass
                continue

            # During a pause resume only entries this process already received.
            # touch checks the exact owner atomically and cannot claim a new entry.
            message_id, job = ready
            pending.pop(message_id)
            self.active[source] += 1
            owned = False
            confirmed = False
            try:
                touched = await touch_reliable_job(queue_name=queue_name, job=job)
                if touched is True:
                    owned = True
                    return job
                if touched is False:
                    confirmed = not await self._redis_entry_pending(queue_name, message_id)
                    if confirmed:
                        self.watch_workspace(job)
            finally:
                if not owned:
                    self.finish_reliable(source, job, confirmed=confirmed, retry_after=5)

    def finish_reliable(self, source, job, *, confirmed, retry_after):
        if not confirmed:
            self.pending[source][job["_reliable_stream_id"]] = (
                job, asyncio.get_running_loop().time() + retry_after,
            )
        self.finished(source)

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Control one Redactor instance by its local socket")
    parser.add_argument("socket")
    parser.add_argument("command", choices=("pause", "resume", "status"))
    args = parser.parse_args()
    asyncio.run(request(args.socket, args.command))
