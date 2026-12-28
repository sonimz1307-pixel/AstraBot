"""Admission gate shared by every consumer in one SiteImage event loop."""
import asyncio
from uuid import uuid4


class SiteImageDrain:
    def __init__(self):
        self.ready = asyncio.Event()
        self.active = 0

    async def monitor(self, control):
        from gen_queue_control import WorkerActivity
        worker = uuid4().hex
        while True:
            try:
                pause = await control.redis.get(control.pause_key)
                if pause:
                    self.ready.clear()
                else:
                    self.ready.set()
                await control.publish(worker, WorkerActivity(pause_id=pause, active_jobs=self.active))
            except Exception as exc:
                self.ready.clear()
                print(f"[siteimage] maintenance status unavailable: {type(exc).__name__}", flush=True)
            await asyncio.sleep(1)


class SiteImageSlot(asyncio.Semaphore):
    def __init__(self, capacity, drain):
        super().__init__(capacity)
        self.drain = drain

    async def acquire(self):
        await super().acquire()
        try:
            while not self.drain.ready.is_set():
                await self.drain.ready.wait()
            self.drain.active += 1
            return True
        except BaseException:
            super().release()
            raise

    def release(self):
        self.drain.active -= 1
        super().release()
