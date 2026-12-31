import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException

from app.routers.kling3_kie import kling3_kie_callback
from kling3_kie_flow import Kling3KieError, Kling3KieRejected
from kling3_kie_recovery import Kling3Recovery
from worker_redactor import _process_recoverable_kling3


class MemoryJournal:
    def __init__(self):
        self.hashes = {}

    async def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    async def hsetnx(self, key, field, value):
        fields = self.hashes.setdefault(key, {})
        if field in fields:
            return False
        fields[field] = value
        return True

    async def hset(self, key, field, value):
        self.hashes.setdefault(key, {})[field] = value


class Kling3RestartTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.redis = MemoryJournal()
        self.callback_base = "https://api.example.test"
        self.video_url = "https://media.example.test/result.mp4"

    def job(self, origin):
        return {
            "job_id": uuid4().hex,
            "kind": "workspace_kling3_kie_run" if origin == "workspace" else "tg_kling3_kie_run",
            "origin": origin, "generation_id": uuid4().hex, "chat_id": 1001, "user_id": 1001,
            "charge_ref_id": str(uuid4()), "charge_tokens": 7, "prompt": "regression test",
        }

    async def test_lost_acceptance_then_restart_recovers_each_channel_once(self):
        for origin in ("workspace", "telegram"):
            with self.subTest(origin=origin):
                job = self.job(origin)
                initial = Kling3Recovery(self.redis, self.callback_base)
                restarted = Kling3Recovery(self.redis, self.callback_base)
                task_id = "kie-task-" + origin
                status = {"code": 200, "data": {
                    "taskId": task_id, "state": "success", "resultJson": {"resultUrls": [self.video_url]},
                }}
                with (
                    patch("kling3_kie_recovery.create_kling3_kie_task", side_effect=Kling3KieError("connection reset")) as create,
                    patch("kling3_kie_recovery.get_kling3_kie_task", return_value=status) as read_status,
                    patch("worker_redactor._deliver_kling3_kie", new_callable=AsyncMock) as deliver,
                    patch("worker_redactor._refund_recovered_kling3") as refund,
                    patch("worker_redactor.add_tokens") as write_balance,
                ):
                    self.assertFalse(await _process_recoverable_kling3(job, initial))
                    self.assertFalse(await _process_recoverable_kling3(job, restarted))
                    read_status.assert_not_awaited()
                    deliver.assert_not_awaited()
                    callback = create.await_args.kwargs["callback_url"]
                    job_id, token = callback.split("/")[-2:]
                    self.assertEqual(job_id, job["job_id"])
                    with self.assertRaises(PermissionError):
                        await restarted.bind_callback(job_id, "wrong-token", task_id)
                    await restarted.bind_callback(job_id, token, task_id)
                    await restarted.bind_callback(job_id, token, task_id)
                    with self.assertRaises(ValueError):
                        await restarted.bind_callback(job_id, token, "unrelated-task")
                    self.assertTrue(await _process_recoverable_kling3(job, restarted))
                    self.assertTrue(await _process_recoverable_kling3(job, initial))
                    create.assert_awaited_once()
                    read_status.assert_awaited_once_with(task_id)
                    deliver.assert_awaited_once_with(job, task_id, self.video_url, recoverable=True)
                    refund.assert_not_called()
                    write_balance.assert_not_called()

    async def test_confirmed_rejection_refunds_only_once_on_replay(self):
        job = self.job("telegram")
        with (
            patch("kling3_kie_recovery.create_kling3_kie_task", side_effect=Kling3KieRejected("validation error")) as create,
            patch("worker_redactor._refund_recovered_kling3") as refund,
            patch("worker_redactor.tg_send_message", new_callable=AsyncMock) as notice,
        ):
            self.assertTrue(await _process_recoverable_kling3(job, Kling3Recovery(self.redis, self.callback_base)))
            self.assertTrue(await _process_recoverable_kling3(job, Kling3Recovery(self.redis, self.callback_base)))
            create.assert_awaited_once()
            refund.assert_called_once_with(job)
            notice.assert_awaited_once()

    async def test_callback_rejects_unsigned_request_before_opening_redis(self):
        with patch("app.routers.kling3_kie.get_redis", new_callable=AsyncMock) as redis:
            with self.assertRaises(HTTPException) as error:
                await kling3_kie_callback(uuid4().hex, "token", {"data": {"taskId": "kie-task"}}, "", "")
            self.assertEqual(error.exception.status_code, 403)
            redis.assert_not_awaited()

    async def test_lost_telegram_delivery_response_is_not_resent(self):
        job = self.job("telegram")
        task_id = "kie-task"
        status = {"code": 200, "data": {
            "taskId": task_id, "state": "success", "resultJson": {"resultUrls": [self.video_url]},
        }}
        with (
            patch("kling3_kie_recovery.create_kling3_kie_task", return_value=status) as create,
            patch("kling3_kie_recovery.get_kling3_kie_task", return_value=status),
            patch("worker_redactor._deliver_kling3_kie", side_effect=TimeoutError) as deliver,
            patch("worker_redactor._refund_recovered_kling3") as refund,
            patch("builtins.print"),
        ):
            with self.assertRaises(TimeoutError):
                await _process_recoverable_kling3(job, Kling3Recovery(self.redis, self.callback_base))
            self.assertFalse(await _process_recoverable_kling3(job, Kling3Recovery(self.redis, self.callback_base)))
            create.assert_awaited_once()
            deliver.assert_awaited_once()
            refund.assert_not_called()
