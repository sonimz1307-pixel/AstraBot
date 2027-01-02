
"""Verify Telegram and SiteMedia intake with disposable queues and no providers."""
import ast
from unittest.mock import patch
import asyncio
from collections import Counter
from pathlib import Path
import os
import time
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock
from urllib.parse import urlsplit
from uuid import uuid4
import unittest


def _load_function(file, name, namespace):
    file = Path(__file__).resolve().parents[1] / file
    module = ast.parse(file.read_text(encoding="utf-8"))
    declaration = next(node for node in module.body if getattr(node, "name", None) == name)
    exec(compile(ast.Module(body=[declaration], type_ignores=[]), str(file), "exec"), namespace)
    return namespace[name]


async def _until(predicate, timeout=15):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


async def _stop(task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _exercise_redis():
    from queue_redis import _queue_key, dequeue_job, enqueue_job, get_redis
    from tg_update_queue import _completed_key, _keys, ack_tg_update_job, dequeue_tg_update_job, enqueue_tg_update_job
    from worker_intake import WorkerIntake

    prefix = "test_worker_intake_" + uuid4().hex
    redis = await get_redis()
    media_queue, telegram_queue = prefix + "_site", prefix + "_tg"
    tg_keys = _keys(telegram_queue)
    tasks = []
    held = asyncio.Event()
    active = asyncio.Event()
    delivered = Counter()
    site = WorkerIntake()
    telegram = WorkerIntake()
    serial_slot = asyncio.Semaphore(1)

    async def deliver_site(job):
        async with serial_slot:
            active.set()
            await held.wait()
            delivered[job["job_id"]] += 1

    async def dequeue_site(*, timeout_sec, queue_name):
        return await dequeue_job(timeout_sec=1, queue_name=queue_name)

    namespace = {
        "asyncio": asyncio, "os": os, "Dict": Dict, "Any": Any, "Optional": Optional,
        "_handle": deliver_site, "dequeue_job": dequeue_site,
    }
    for name in ("VIDEO", "OMNI", "MUSIC", "TTS", "TG_TTS", "VEO_RELAX", "GROK15"):
        namespace[f"{name}_CONCURRENCY"] = 1
    run_site = _load_function("worker_workspace_media.py", "_consume_queue", namespace)
    received = asyncio.Event()
    release_tg = asyncio.Event()

    async def deliver_tg(job):
        received.set()
        await release_tg.wait()
        delivered[job["job_id"]] += 1

    async def no_recovery(last):
        return last

    run_tg = _load_function("worker_tg_update.py", "main_loop", {
        "asyncio": asyncio, "time": time, "traceback": __import__("traceback"),
        "log_checkout_configuration": lambda: None, "_recover_if_needed": no_recovery,
        "TG_UPDATE_QUEUE_NAME": telegram_queue, "TG_UPDATE_MAX_ATTEMPTS": 3,
        "TG_UPDATE_PROCESSING_TIMEOUT_SEC": 5, "TG_UPDATE_DEQUEUE_TIMEOUT_SEC": 0.2,
        "TG_UPDATE_WORKER_SLEEP_SEC": 0.05, "TG_UPDATE_WARN_DELAY_SEC": 30,
        "dequeue_tg_update_job": dequeue_tg_update_job, "_heartbeat_loop": AsyncMock(),
        "_handle_job": deliver_tg, "ack_tg_update_job": ack_tg_update_job,
        "telegram_update_kind": lambda update: "fixture",
        "format_worker_update_timing": lambda **kwargs: kwargs["outcome"],
    })

    async def put_tg(id_):
        return await enqueue_tg_update_job({"job_id": id_, "update": {}}, queue_name=telegram_queue)

    try:
        await enqueue_job({"job_id": "site-active", "backend": "kie"}, queue_name=media_queue)
        await enqueue_job({"job_id": "site-in-memory", "backend": "kie"}, queue_name=media_queue)
        await put_tg("tg-active")
        tasks.extend([
            asyncio.create_task(run_site(media_queue, "site:legacy", intake=site)),
            asyncio.create_task(run_tg(telegram)),
        ])
        await _until(lambda: active.is_set() and site.active["site:legacy"] == 2 and received.is_set())
        site.command("pause")
        telegram.command("pause")
        assert not site.command("status")["drained"]
        assert not telegram.command("status")["drained"]
        assert await redis.llen(_queue_key(media_queue)) == 0
        # An already-issued blocking pop can return before the pause is acknowledged.
        # Wait for the claim to leave Redis while keeping both handlers blocked.
        await _until(lambda: not any(site.claiming.values()))
        await enqueue_job({"job_id": "site-queued", "backend": "kie"}, queue_name=media_queue)
        await put_tg("tg-queued")
        await put_tg("tg-queued")
        held.set()
        release_tg.set()
        await _until(lambda: site.command("status")["drained"] and telegram.command("status")["drained"])
        assert delivered == Counter({"site-active": 1, "site-in-memory": 1, "tg-active": 1}), delivered
        assert await redis.llen(_queue_key(media_queue)) == 1
        assert await redis.llen(tg_keys["ready"]) == 1
        site.command("resume")
        telegram.command("resume")
        await _until(lambda: delivered["site-queued"] == 1 and delivered["tg-queued"] == 1)
        await asyncio.sleep(0.25)
        await put_tg("tg-queued")
        await asyncio.sleep(0.35)
        assert set(delivered) == {"site-active", "site-in-memory", "tg-active", "site-queued", "tg-queued"}
        assert all(count == 1 for count in delivered.values()), delivered
        assert await redis.zcard(tg_keys["processing"]) == 0
        assert await redis.llen(tg_keys["ready"]) == 0
        assert await redis.llen(_queue_key(media_queue)) == 0
    finally:
        for task in tasks:
            await _stop(task)
        await redis.delete(
            _queue_key(media_queue), *[key for name, key in tg_keys.items() if name != "completed"],
            _completed_key(tg_keys, "tg-active"), _completed_key(tg_keys, "tg-queued"),
        )



async def _exercise_sql_poll():
    from types import SimpleNamespace
    from worker_intake import WorkerIntake

    intake = WorkerIntake()
    created = Counter()
    delivered = Counter()
    waiting = ["old"]
    provider_waiting = set()
    submitted = asyncio.Event()

    def claim(action, **kwargs):
        assert action == "claim"
        if waiting:
            return {"id": waiting.pop(0), "submit_authorized": True}
        return None

    async def process(job):
        id_ = job["id"]
        if job.get("submit_authorized"):
            created[id_] += 1
            provider_waiting.add(id_)
            submitted.set()
        else:
            delivered[id_] += 1

    def claim_poll(id_, owner):
        if id_ in provider_waiting:
            provider_waiting.remove(id_)
            return {"id": id_, "provider_task_id": f"fixture-{id_}"}
        return None

    async def no_notice(*args):
        pass

    file = Path(__file__).resolve().parents[1] / "app/services/kling4_service.py"
    tree = ast.parse(file.read_text(encoding="utf-8"))
    run_func = next(node for node in tree.body if getattr(node, "name", None) == "run_worker")
    scope = {
        "asyncio": asyncio, "os": SimpleNamespace(getenv=lambda name, default: "1"),
        "uuid4": uuid4, "enabled": lambda: True, "rpc": claim,
        "process_claimed": process, "notify_started": no_notice, "notify_finished": AsyncMock(),
        "_claim_paused_kling4_poll": claim_poll,
        "_finished_kling4_deliveries": lambda ids: set(ids) & delivered.keys(),
        "LOG": __import__("logging").getLogger(__name__),
    }
    exec(compile(ast.Module(body=[run_func], type_ignores=[]), str(file), "exec"), scope)
    task = asyncio.create_task(scope["run_worker"](intake=intake))
    try:
        await _until(submitted.is_set)
        intake.command("pause")
        waiting.append("new")
        assert not intake.command("status")["drained"]
        await _until(lambda: intake.command("status")["drained"], timeout=12)
        assert waiting == ["new"]
        assert created == Counter(old=1) and delivered == Counter(old=1)
        intake.command("resume")
        await _until(lambda: created["new"] == 1)
        assert created == Counter(old=1, new=1)
    finally:
        await _stop(task)


class WorkerIntakeTests(unittest.IsolatedAsyncioTestCase):
    async def test_redis_pause_drains_owned_jobs_and_keeps_new_jobs_queued(self):
        url = os.getenv("NABEX_TEST_REDIS_URL", "")
        if not url:
            self.skipTest("Disposable Redis is unavailable")
        self.assertIn(urlsplit(url).hostname, {"127.0.0.1", "localhost", "::1"})
        with patch.dict(os.environ, {"REDIS_URL": url}):
            try:
                await _exercise_redis()
            finally:
                from queue_redis import _reset_redis_client

                await _reset_redis_client()

    async def test_kling4_pause_continues_polling_an_existing_job_without_recreating_it(self):
        await _exercise_sql_poll()
