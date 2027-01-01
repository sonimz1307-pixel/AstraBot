"""Recover a queued Kling 3.0 New submission without calling createTask twice."""

import json
import os
from secrets import compare_digest, token_urlsafe
from urllib.parse import urlsplit

from kling3_kie_flow import (
    Kling3KieError,
    Kling3KieRejected,
    create_kling3_kie_task,
    extract_kling3_kie_task_id,
    get_kling3_kie_task,
    normalize_kling3_kie_task,
)

QUEUE_NAME = (os.getenv("KLING3_KIE_QUEUE_NAME") or "").strip() or "kling3_kie"
KINDS = {"tg_kling3_kie_run", "workspace_kling3_kie_run"}


def configured_callback_base():
    base = (os.getenv("KLING3_KIE_CALLBACK_BASE_URL") or "").strip().rstrip("/")
    if base:
        parsed = urlsplit(base)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
            raise ValueError("KLING3_KIE_CALLBACK_BASE_URL must be a public HTTPS base URL")
    return base


class Kling3Recovery:
    def __init__(self, redis, callback_base=""):
        self.redis = redis
        self.callback_base = callback_base

    def key(self, job_id):
        return f"nabex:kling3-kie-recovery:{QUEUE_NAME}:{job_id}"

    async def submit(self, job_id, inputs, *, review_input=None):
        key = self.key(job_id)
        if await self.redis.hget(key, "submit_started"):
            return
        # A denied input is durable and competes for the same atomic claim as
        # a provider submission. A replay cannot start a denied job.
        if review_input is not None:
            denial = await review_input()
            if denial:
                await self.redis.hsetnx(key, "submit_started", json.dumps({
                    "status": "failed", "moderation_denial": denial,
                }))
                return
        await self.redis.hsetnx(key, "callback_token", token_urlsafe(32))
        token = await self.redis.hget(key, "callback_token")
        callback_url = f"{self.callback_base}/api/kling3-kie/callback/{job_id}/{token}"
        # No subprocess, API error, timeout or expired worker lease clears this claim.
        if not await self.redis.hsetnx(key, "submit_started", "1"):
            return
        try:
            created = await create_kling3_kie_task(**inputs, request_id=job_id, callback_url=callback_url)
        except Kling3KieRejected:
            await self.redis.hsetnx(key, "outcome", json.dumps({"status": "failed"}))
            return
        except Kling3KieError:
            return
        await self._bind_task(job_id, extract_kling3_kie_task_id(created))

    async def _bind_task(self, job_id, task_id):
        if not task_id:
            return
        key = self.key(job_id)
        await self.redis.hsetnx(key, "task_id", task_id)
        if await self.redis.hget(key, "task_id") != task_id:
            raise ValueError("Conflicting KIE task ID")

    async def bind_callback(self, job_id, token, task_id):
        key = self.key(job_id)
        expected = await self.redis.hget(key, "callback_token")
        if not expected or not token.isascii() or not compare_digest(token, expected):
            raise PermissionError("Unknown Kling callback")
        if await self.redis.hget(key, "submit_started") != "1":
            raise PermissionError("Kling submission has not started")
        await self._bind_task(job_id, task_id)

    async def reconcile(self, job_id):
        key = self.key(job_id)
        recorded = await self.redis.hget(key, "outcome")
        if recorded:
            return json.loads(recorded)
        submission = await self.redis.hget(key, "submit_started")
        if submission and submission != "1":
            return json.loads(submission)
        task_id = await self.redis.hget(key, "task_id")
        if not task_id:
            return None
        raw = await get_kling3_kie_task(task_id)
        if str(raw.get("code")) not in {"0", "200"} or extract_kling3_kie_task_id(raw) != task_id:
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
