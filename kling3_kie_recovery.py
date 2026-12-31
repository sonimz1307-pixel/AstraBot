"""Durable submission journal for the queued Kling 3.0 New flow."""
import json
from secrets import token_urlsafe

from kling3_kie_flow import (
    Kling3KieError,
    create_kling3_kie_task,
    extract_kling3_kie_task_id,
    get_kling3_kie_task,
    normalize_kling3_kie_task,
)


class Kling3Recovery:
    def __init__(self, redis, prefix, callback_base, *, create=None, read_status=None):
        self.redis = redis
        self.prefix = prefix
        self.callback_base = callback_base.rstrip("/")
        self.create = create or create_kling3_kie_task
        self.read_status = read_status or get_kling3_kie_task

    def key(self, job_id):
        return f"{self.prefix}:{job_id}"

    async def register(self, job_id, inputs, *, metadata=None):
        # HSETNX stores the complete submission before a worker can send it.
        job = {"inputs": inputs, "callback_token": token_urlsafe(32)}
        if metadata is not None:
            job["metadata"] = metadata
        return await self.redis.hsetnx(self.key(job_id), "job", json.dumps(job))

    async def submit(self, job_id):
        key = self.key(job_id)
        raw = await self.redis.hget(key, "job")
        if raw is None:
            raise LookupError(job_id)
        job = json.loads(raw)
        # Once set, this marker is never released by a timeout or a worker restart.
        if not await self.redis.hsetnx(key, "submit_started", "1"):
            return await self.redis.hget(key, "task_id")
        callback_url = f"{self.callback_base}/{job_id}/{job['callback_token']}"
        try:
            created = await self.create(
                **job["inputs"], request_id=job_id, callback_url=callback_url
            )
        except Kling3KieError:
            return None
        task_id = extract_kling3_kie_task_id(created)
        return await self._bind_task(job_id, task_id)

    async def _bind_task(self, job_id, task_id):
        if not task_id:
            return None
        key = self.key(job_id)
        await self.redis.hsetnx(key, "task_id", task_id)
        saved = await self.redis.hget(key, "task_id")
        if saved != task_id:
            raise ValueError("Conflicting KIE task ID")
        return saved

    async def callback(self, job_id, token, payload):
        from secrets import compare_digest

        key = self.key(job_id)
        raw = await self.redis.hget(key, "job")
        if raw is None or not compare_digest(token, json.loads(raw)["callback_token"]):
            raise PermissionError("Unknown Kling callback")
        if not await self.redis.hget(key, "submit_started"):
            raise PermissionError("Kling submission has not started")
        task_id = extract_kling3_kie_task_id(payload)
        if not task_id:
            raise ValueError("Missing KIE task ID")
        await self._bind_task(job_id, task_id)

    async def reconcile(self, job_id):
        key = self.key(job_id)
        recorded = await self.redis.hget(key, "outcome")
        if recorded:
            return json.loads(recorded)
        task_id = await self.redis.hget(key, "task_id")
        if not task_id:
            # No provider response yet. Never resubmit or refund this state.
            return None
        raw = await self.read_status(task_id)
        if extract_kling3_kie_task_id(raw) != task_id:
            return None
        task = normalize_kling3_kie_task(raw)
        if task["status"] == "failed":
            result = {"status": "failed", "task_id": task_id}
        elif task["finished"] and task["video_url"]:
            result = {"status": "succeeded", "task_id": task_id, "video_url": task["video_url"]}
        else:
            return None
        await self.redis.hsetnx(key, "outcome", json.dumps(result))
        return json.loads(await self.redis.hget(key, "outcome"))
