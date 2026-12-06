import unittest
from unittest.mock import AsyncMock, patch

import veo31_fast_relax_kie as veo


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class Veo31FastRelaxRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_task_id_is_persisted_before_polling(self):
        callback = AsyncMock()
        with (
            patch.object(veo.aiohttp, "ClientSession", return_value=_FakeSession()),
            patch.object(veo, "_kie_request_json", new=AsyncMock(return_value={"data": {"taskId": "veo-task"}})) as create,
            patch.object(veo, "_poll_task", new=AsyncMock(return_value="https://storage.example/video.mp4")) as poll,
        ):
            result = await veo.run_veo31_fast_relax(
                user_id=7, prompt="A slow pan", resolution="720p", on_task_id=callback
            )
        self.assertEqual(result, "https://storage.example/video.mp4")
        callback.assert_awaited_once_with("veo-task")
        self.assertEqual(create.await_args.args[2], "/api/v1/veo/generate")
        poll.assert_awaited_once_with(poll.await_args.args[0], "veo-task")

    async def test_resume_polls_existing_task_without_creating_another(self):
        with (
            patch.object(veo.aiohttp, "ClientSession", return_value=_FakeSession()),
            patch.object(veo, "_kie_request_json", new=AsyncMock()) as create,
            patch.object(veo, "_poll_task", new=AsyncMock(return_value="https://storage.example/video.mp4")) as poll,
        ):
            result = await veo.run_veo31_fast_relax(
                user_id=7, prompt="Resume", resolution="720p", resume_task_id="existing-task"
            )
        self.assertTrue(result.endswith("video.mp4"))
        create.assert_not_awaited()
        poll.assert_awaited_once_with(poll.await_args.args[0], "existing-task")

    async def test_uncertain_create_is_pending_not_terminal_failure(self):
        with (
            patch.object(veo.aiohttp, "ClientSession", return_value=_FakeSession()),
            patch.object(veo, "_kie_request_json", new=AsyncMock(side_effect=TimeoutError("lost response"))),
        ):
            with self.assertRaises(veo.Veo31FastRelaxPendingError):
                await veo.run_veo31_fast_relax(user_id=7, prompt="Do not duplicate", resolution="720p")
