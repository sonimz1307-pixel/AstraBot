"""Disposable Render acceptance probe; no provider handler is loaded."""
import ast
import asyncio
from collections import Counter
import inspect
import json
import logging
import os
from pathlib import Path
import sys
from types import SimpleNamespace, ModuleType
from typing import Any, Dict, Optional
from urllib.parse import urlsplit
from uuid import uuid4

from redis.asyncio import Redis
from seedance_toapis_stage import STAGING_REDIS_HOST
from gen_queue_control import GenQueueControl
from siteimage_probe_src.siteimage_drain import SiteImageDrain, SiteImageSlot

LISTS = ("workspace_image", "gpt_image2", "nb2lite", "seedream5", "midjourney_tg")
STREAMS = ("nano_banana_3", "gpt_image_26")
TRENDS = ("trend_image", "trend_seedream5")
ALL = LISTS + STREAMS + TRENDS


def load_loop(file, names, dependencies):
    source = Path("siteimage_probe_src", file).read_text(encoding="utf-8")
    tree = ast.parse(source)
    tree.body = [n for n in tree.body if getattr(n, "name", None) in names]
    assert len(tree.body) == len(names)
    scope = {**globals(), **dependencies}
    exec(compile(tree, file, "exec"), scope)
    return [scope[name] for name in names]


async def run():
    if os.getenv("RENDER_SERVICE_ID") != "srv-d8md6pjtqb8s73bugts0" or urlsplit(os.environ["REDIS_URL"]).hostname != STAGING_REDIS_HOST:
        raise RuntimeError("Requires isolated Render worker and Redis")
    redis = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    prefix = "nbp233_probe_" + uuid4().hex
    control = GenQueueControl(redis, prefix)
    workloads = {k: [] for k in TRENDS}
    active, delivered = set(), Counter()
    finish = asyncio.Event()
    tasks = []

    def key(k):
        assert k in ALL
        return prefix + ":" + k

    async def push(k, seq):
        job = {"job_id":f"{k}/{seq}", "generation_id":str(seq), "provider":k, "kind":"workspace_image_run"}
        if k in LISTS:
            await redis.rpush(key(k), json.dumps(job))
        elif k in STREAMS:
            await redis.xadd(key(k), {"payload":json.dumps(job)})
        else:
            workloads[k].append(job)

    async def handle(job, *args, **kwargs):
        ident = job["job_id"]
        if ident.endswith("/1"):
            active.add(ident)
            await finish.wait()
        delivered[ident] += 1
        return True

    async def pop(queue_names, **kwargs):
        pair = await redis.blpop(key(queue_names[0]), timeout=1)
        return json.loads(pair[1]) if pair else None

    async def read(queue_name, consumer_name, **kwargs):
        rows = await redis.xreadgroup("fixture", consumer_name, {key(queue_name):">"}, count=1, block=250)
        if rows:
            idx, fields = rows[0][1][0]
            return {**json.loads(fields["payload"]), "stream_id":idx}

    async def ack(queue_name, job):
        assert await redis.xack(key(queue_name), "fixture", job["stream_id"]) == 1
        return True

    async def yes(**kwargs):
        return True

    async def conn():
        return redis

    async def process(job, *args, **kwargs):
        return await handle(job)

    async def stop():
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        tasks.clear()

    async def until(check):
        async with asyncio.timeout(18):
            while not check():
                for task in tasks:
                    if task.done():
                        task.result()
                        raise RuntimeError("Consumer stopped")
                await asyncio.sleep(.05)

    def start():
        drain = SiteImageDrain()
        tasks.append(asyncio.create_task(drain.monitor(control)))
        pools = {k:SiteImageSlot(2,drain) for k in LISTS}
        _, consume = load_loop("worker_workspace_image.py", ["_run_acquired_job","_consume_queue"], {"dequeue_job":pop})
        for k in LISTS:
            tasks.append(asyncio.create_task(consume(queue_name=k,sem=pools[k],processor=handle,queue_label=k)))
        for k,name,file in [(STREAMS[0],"nb3","nano_banana_3_queue.py"),(STREAMS[1],"image26","gpt_image_26_queue.py")]:
            worker, = load_loop(file,[name+"_worker"],{
                name.upper()+"_QUEUE":k,"process_"+name:process,"dequeue_reliable_job":read,
                "ack_reliable_job":ack,"touch_reliable_job":yes,"get_redis":conn})
            extra = {"enabled":True} if name=="nb3" else {}
            tasks.append(asyncio.create_task(worker(handle,slot=SiteImageSlot(1,drain),**extra)))
        def claim(*,model_keys,**kwargs):
            q = workloads["trend_image" if model_keys==["gpt_image_2_kie"] else "trend_seedream5"]
            if q:
                job=q.pop(0)
                return {**job,"id":job["job_id"]}
        async def lease(job,*args,**kwargs):
            await handle(job)
        sys.modules["worker_trends"]=SimpleNamespace(_with_lease=lease,LEASE_SECONDS=60,POLL_SECONDS=.1)
        trend,=load_loop("trend_model_consumer.py",["run_model_group"],{
            "MODELS":{"gpt_image_2_kie","seedream_5_pro"}, "READY_SECONDS":1,"trend_capacity":lambda _:1,
            "socket":__import__("socket"),"LOG":logging.getLogger("probe"),
            "finance":SimpleNamespace(touch_model_worker=lambda *a:{"shared_workers_enabled":True},claim_model_run=claim)})
        for group,model,pool in [("image","gpt_image_2_kie","workspace_image"),("seedream5","seedream_5_pro","seedream5")]:
            tasks.append(asyncio.create_task(trend(group,[model],pools[pool],2)))
        return drain

    try:
        for k in STREAMS:
            await redis.xgroup_create(key(k),"fixture","0",mkstream=True)
        for k in ALL:
            await push(k,1)
        drain=start()
        await until(lambda:len(active)==len(ALL))
        pause=await control.pause()
        await until(lambda:not drain.ready.is_set())
        # A claim that began before the pause may still be inside BLPOP. Wait
        # for those reads to finish before simulating arrivals behind the gate.
        await asyncio.sleep(1.5)
        for k in ALL:
            await push(k,2)
        try:
            await control.wait(pause,1,.4)
        except TimeoutError:
            pass
        else:
            raise AssertionError("Published drained while active")
        finish.set()
        await control.wait(pause,1,12)
        assert delivered==Counter({k+"/1":1 for k in ALL})
        await stop()
        drain=start()
        await asyncio.sleep(1.4)
        assert not drain.ready.is_set() and sum(delivered.values())==len(ALL)
        assert await control.resume(pause)
        await until(lambda:sum(delivered.values())>=2*len(ALL))
        assert delivered==Counter({f"{k}/{seq}":1 for k in ALL for seq in (1,2)})
        for k in STREAMS:
            assert (await redis.xpending(key(k),"fixture"))["pending"]==0
        print("[nbp233-probe] PASS lists=5 streams=2 trend_groups=2 completed=18 duplicates=0",flush=True)
    finally:
        finish.set()
        await stop()
        for pattern in [prefix+":*",control.queue_key+":*"]:
            keys=[k async for k in redis.scan_iter(match=pattern)]
            if keys:
                await redis.delete(*keys)
        await redis.aclose()


if __name__=="__main__":
    asyncio.run(asyncio.wait_for(run(),90))
