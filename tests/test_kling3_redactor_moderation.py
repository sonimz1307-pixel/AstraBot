import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from kling3_kie_flow import Kling3KieError
from kling3_kie_recovery import Kling3Recovery
from video_moderation import VideoModerationDenied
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


class KlingModerationTests(unittest.IsolatedAsyncioTestCase):
    async def test_lost_acceptance_then_restart_recovers_each_channel_once(self):
        self.video_url = "https://media.example.test/result.mp4"
        self.callback_base = "https://api.example.test"
        self.redis = MemoryJournal()
        for origin in ("workspace", "telegram"):
            with self.subTest(origin=origin):
                job = dict(job_id=uuid4().hex, origin=origin, user_id=1001, chat_id=1001,
                           kind="workspace_kling3_kie_run" if origin == "workspace" else "tg_kling3_kie_run")
                initial = Kling3Recovery(self.redis, self.callback_base)
                restarted = Kling3Recovery(self.redis, self.callback_base)
                task_id = "kie-task-" + origin
                status = {"code": 200, "data": {
                    "taskId": task_id, "state": "success", "resultJson": {"resultUrls": [self.video_url]},
                }}
                with (
                    patch("video_moderation.review_input", new_callable=AsyncMock),
                    patch("video_moderation.review_delivery", new_callable=AsyncMock),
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

    async def test_policy_rejection_survives_replay_before_create_and_before_delivery(self):
        for before_create in (True, False):
            with self.subTest(before_create=before_create):
                job = dict(job_id=uuid4().hex, kind="tg_kling3_kie_run", origin="telegram",
                           user_id=1001, chat_id=1001, charge_tokens=7, prompt="fixture")
                redis = MemoryJournal()
                status = {"code": 200, "data": {"taskId": "task", "state": "success",
                          "resultJson": {"resultUrls": ["https://media.example.test/test.mp4"]}}}
                denied = VideoModerationDenied("Policy blocked by test")
                with (
                    patch("video_moderation.review_input", new_callable=AsyncMock,
                          side_effect=denied if before_create else None),
                    patch("video_moderation.review_delivery", new_callable=AsyncMock,
                          side_effect=None if before_create else denied) as output,
                    patch("kling3_kie_recovery.create_kling3_kie_task", return_value=status) as create,
                    patch("kling3_kie_recovery.get_kling3_kie_task", return_value=status),
                    patch("worker_redactor._deliver_kling3_kie", new_callable=AsyncMock) as deliver,
                    patch("worker_redactor._refund_recovered_kling3") as refund,
                    patch("video_moderation.telegram_refund_notice", return_value="confirmed refund") as balance,
                    patch("worker_redactor.tg_send_message", return_value=123) as notify,
                ):
                    for _ in range(2):
                        self.assertTrue(await _process_recoverable_kling3(
                            job, Kling3Recovery(redis, "https://api.example.test"),
                        ))
                    if before_create:
                        create.assert_not_awaited()
                        output.assert_not_awaited()
                    else:
                        create.assert_awaited_once()
                        output.assert_awaited_once()
                    deliver.assert_not_awaited()
                    refund.assert_called_once_with(job)
                    balance.assert_awaited_once_with("❌ Policy blocked by test", 7, 1001)
                    notify.assert_awaited_once_with(1001, "confirmed refund", hold_on_ambiguous=True)


if __name__ == "__main__":
    unittest.main()
