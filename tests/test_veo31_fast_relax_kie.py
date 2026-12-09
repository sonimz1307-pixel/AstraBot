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
class _FakeResponse:
    def __init__(self, payload, status=200):
        import json
        self._text = json.dumps(payload)
        self.status = status

    async def text(self):
        return self._text


class _FakeRequest:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *_args):
        return False


class _RecordingSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, *, headers=None, params=None, json=None):
        self.calls.append({
            "method": method, "url": url, "headers": headers,
            "params": params, "json": json,
        })
        if not self.responses:
            raise AssertionError("Unexpected provider HTTP request")
        return _FakeRequest(self.responses.pop(0))


class Veo31KieTransportContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_image_video_sends_kie_contract_and_extracts_completed_result(self):
        session = _RecordingSession([
            _FakeResponse({"code": 200, "data": {"taskId": "veo-fixture-task"}}),
            _FakeResponse({
                "code": 200,
                "data": {
                    "successFlag": "1",
                    "response": {"resultUrls": ["https://cdn.fixture.test/veo.mp4"]},
                },
            }),
        ])
        with (
            patch.object(veo, "KIE_API_BASE", "https://api.kie.ai"),
            patch.object(veo, "KIE_API_TOKEN", "offline-fixture-token"),
            patch.object(veo.aiohttp, "ClientSession", return_value=session),
        ):
            result = await veo.run_veo31_fast_relax(
                user_id=7,
                prompt="Fixture image-to-video prompt",
                mode="image_to_video",
                resolution="720p",
                aspect_ratio="16:9",
                image_urls=["https://storage.fixture.test/start.jpg"],
            )

        self.assertEqual(result, "https://cdn.fixture.test/veo.mp4")
        self.assertEqual(len(session.calls), 2)
        create, poll = session.calls
        self.assertEqual(create["method"], "POST")
        self.assertEqual(create["url"], "https://api.kie.ai/api/v1/veo/generate")
        self.assertEqual(create["headers"]["Authorization"], "Bearer offline-fixture-token")
        self.assertEqual(create["json"]["prompt"], "Fixture image-to-video prompt")
        self.assertEqual(create["json"]["model"], veo.KIE_VEO31_RELAX_MODEL)
        self.assertEqual(create["json"]["generationType"], "FIRST_AND_LAST_FRAMES_2_VIDEO")
        self.assertEqual(create["json"]["imageUrls"], ["https://storage.fixture.test/start.jpg"])
        self.assertNotIn("audio", create["json"])
        self.assertEqual(poll["method"], "GET")
        self.assertEqual(poll["url"], "https://api.kie.ai/api/v1/veo/record-info")
        self.assertEqual(poll["params"], {"taskId": "veo-fixture-task"})

    async def test_confirmed_veo_failure_is_terminal_and_does_not_fetch_result(self):
        session = _RecordingSession([
            _FakeResponse({"code": 200, "data": {"taskId": "veo-failed-task"}}),
            _FakeResponse({
                "code": 200,
                "data": {"successFlag": "2", "errorMessage": "fixture moderation rejection"},
            }),
        ])
        with (
            patch.object(veo, "KIE_API_BASE", "https://api.kie.ai"),
            patch.object(veo, "KIE_API_TOKEN", "offline-fixture-token"),
            patch.object(veo.aiohttp, "ClientSession", return_value=session),
        ):
            with self.assertRaisesRegex(veo.Veo31FastRelaxTaskFailedError, "fixture moderation rejection"):
                await veo.run_veo31_fast_relax(
                    user_id=7, prompt="Fixture text prompt", resolution="720p"
                )

        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[0]["json"]["generationType"], "TEXT_2_VIDEO")
        self.assertEqual(session.calls[1]["params"], {"taskId": "veo-failed-task"})

