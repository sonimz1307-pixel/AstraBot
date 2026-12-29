from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

import kling45_runner
from kling45_kie import Kling45TaskFailedError, Kling45TaskPendingError


class Kling45RunnerTests(unittest.TestCase):
    def test_creates_persists_task_id_then_polls_success(self):
        calls = []
        persisted = []

        async def fake_create(**kwargs):
            calls.append(("create", kwargs))
            return {"code": 200, "data": {"taskId": "k45-task-1"}}

        async def fake_status(task_id):
            calls.append(("status", task_id))
            return {"code": 200, "data": {
                "taskId": task_id, "state": "success",
                "resultJson": "{\"resultUrls\":[\"https://cdn.example/video.mp4\"]}",
            }}

        async def fake_sleep(_seconds):
            return None

        async def persist(task_id):
            persisted.append(task_id)

        with patch("kling45_runner.create_kling45_task", new=fake_create), \
             patch("kling45_runner.get_kling45_task", new=fake_status), \
             patch("kling45_runner.asyncio.sleep", new=fake_sleep):
            task_id, raw, url = asyncio.run(kling45_runner.run_kling45_task_and_wait(
                prompt="A scene", duration=5, on_task_id=persist,
            ))

        self.assertEqual(task_id, "k45-task-1")
        self.assertEqual(persisted, ["k45-task-1"])
        self.assertEqual(url, "https://cdn.example/video.mp4")
        self.assertEqual(calls[0][0], "create")
        self.assertEqual(calls[1], ("status", "k45-task-1"))


    def test_new_task_requires_durable_persistence_before_provider_submission(self):
        creates = []
        async def fake_create(**kwargs):
            creates.append(kwargs)
            return {"code": 200, "data": {"taskId": "must-not-submit"}}
        with patch("kling45_runner.create_kling45_task", new=fake_create):
            with self.assertRaisesRegex(Exception, "durable taskId persistence callback"):
                asyncio.run(kling45_runner.run_kling45_task_and_wait(
                    prompt="A scene", duration=5,
                ))
        self.assertEqual(creates, [])

    def test_resume_never_creates_a_second_provider_task(self):
        create_calls = []
        async def fake_create(**kwargs):
            create_calls.append(kwargs)
            raise AssertionError("resume must not create")
        async def fake_status(task_id):
            return {"code": 200, "data": {
                "taskId": task_id, "state": "success",
                "resultJson": "{\"resultUrls\":[\"https://cdn.example/resumed.mp4\"]}",
            }}
        with patch("kling45_runner.create_kling45_task", new=fake_create), \
             patch("kling45_runner.get_kling45_task", new=fake_status):
            task_id, _raw, url = asyncio.run(kling45_runner.run_kling45_task_and_wait(
                prompt="ignored on resume", duration=5, resume_task_id="known-task",
            ))
        self.assertEqual(task_id, "known-task")
        self.assertEqual(url, "https://cdn.example/resumed.mp4")
        self.assertEqual(create_calls, [])

    def test_explicit_provider_failure_is_terminal(self):
        async def fake_create(**kwargs):
            return {"code": 200, "data": {"taskId": "failed-task"}}
        async def fake_status(task_id):
            return {"code": 200, "data": {"taskId": task_id, "state": "fail", "failMsg": "provider rejected"}}
        async def fake_sleep(_seconds):
            return None
        async def persist(_task_id):
            return None
        with patch("kling45_runner.create_kling45_task", new=fake_create), \
             patch("kling45_runner.get_kling45_task", new=fake_status), \
             patch("kling45_runner.asyncio.sleep", new=fake_sleep):
            with self.assertRaises(Kling45TaskFailedError):
                asyncio.run(kling45_runner.run_kling45_task_and_wait(
                    prompt="A scene", duration=5, on_task_id=persist,
                ))

    def test_task_id_persistence_failure_does_not_poll_or_resubmit(self):
        creates = []
        async def fake_create(**kwargs):
            creates.append(kwargs)
            return {"code": 200, "data": {"taskId": "unpersisted-task"}}
        async def persist(_task_id):
            raise RuntimeError("Redis unavailable")
        async def fake_status(_task_id):
            raise AssertionError("must not poll without durable task id")
        with patch("kling45_runner.create_kling45_task", new=fake_create), \
             patch("kling45_runner.get_kling45_task", new=fake_status):
            with self.assertRaises(Kling45TaskPendingError):
                asyncio.run(kling45_runner.run_kling45_task_and_wait(
                    prompt="A scene", duration=5, on_task_id=persist,
                ))
        self.assertEqual(len(creates), 1)


if __name__ == "__main__":
    unittest.main()
