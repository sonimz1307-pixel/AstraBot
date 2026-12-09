import unittest
from datetime import datetime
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
        self.assertEqual(create.await_args.args[2], "/api/v1/jobs/createTask")
        self.assertEqual(poll.await_args.args[1], "veo-task")
        self.assertEqual(poll.await_args.kwargs["model"], "veo3_lite")
        self.assertEqual(poll.await_args.kwargs["resolution"], "720p")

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
        self.assertEqual(poll.await_args.args[1], "existing-task")
        self.assertEqual(poll.await_args.kwargs["model"], "veo3_lite")
        self.assertEqual(poll.await_args.kwargs["resolution"], "720p")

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
                    "state": "success",
                    "resultJson": "{\"resultUrls\":[\"https://cdn.fixture.test/veo.mp4\"]}",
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
        self.assertEqual(create["url"], "https://api.kie.ai/api/v1/jobs/createTask")
        self.assertEqual(create["headers"]["Authorization"], "Bearer offline-fixture-token")
        self.assertEqual(create["json"]["model"], "veo-3-1")
        self.assertEqual(create["json"]["input"]["prompt"], "Fixture image-to-video prompt")
        self.assertEqual(create["json"]["input"]["model"], veo.KIE_VEO31_RELAX_MODEL)
        self.assertEqual(create["json"]["input"]["generation_type"], "FIRST_AND_LAST_FRAMES_2_VIDEO")
        self.assertEqual(create["json"]["input"]["image_urls"], ["https://storage.fixture.test/start.jpg"])
        self.assertEqual(create["json"]["input"]["resolution"], "720p")
        self.assertNotIn("audio", create["json"]["input"])
        self.assertEqual(poll["method"], "GET")
        self.assertEqual(poll["url"], "https://api.kie.ai/api/v1/jobs/recordInfo")
        self.assertEqual(poll["params"], {"taskId": "veo-fixture-task"})

    async def test_confirmed_veo_failure_is_terminal_and_does_not_fetch_result(self):
        session = _RecordingSession([
            _FakeResponse({"code": 200, "data": {"taskId": "veo-failed-task"}}),
            _FakeResponse({
                "code": 200,
                "data": {"state": "fail", "failMsg": "fixture moderation rejection"},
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
        self.assertEqual(session.calls[0]["json"]["input"]["generation_type"], "TEXT_2_VIDEO")
        self.assertEqual(session.calls[1]["params"], {"taskId": "veo-failed-task"})




class Veo31ResolutionAndModelTierTests(unittest.IsolatedAsyncioTestCase):
    async def test_1080p_is_requested_on_original_task_without_second_upgrade_call(self):
        session = _RecordingSession([
            _FakeResponse({"code": 200, "data": {"taskId": "veo-1080-task"}}),
            _FakeResponse({
                "code": 200,
                "data": {
                    "state": "success",
                    "resultJson": "{\"resultUrls\":[\"https://cdn.fixture.test/veo-1080.mp4\"]}",
                    "creditsConsumed": 35,
                },
            }),
        ])
        usage_callback = AsyncMock()
        with (
            patch.object(veo, "KIE_API_BASE", "https://api.kie.ai"),
            patch.object(veo, "KIE_API_TOKEN", "offline-fixture-token"),
            patch.object(veo.aiohttp, "ClientSession", return_value=session),
        ):
            result = await veo.run_veo31_fast_relax(
                user_id=7,
                prompt="Fixture direct 1080p",
                resolution="1080p",
                aspect_ratio="9:16",
                on_provider_usage=usage_callback,
            )

        self.assertEqual(result, "https://cdn.fixture.test/veo-1080.mp4")
        self.assertEqual(len(session.calls), 2)
        create = session.calls[0]
        self.assertEqual(create["url"], "https://api.kie.ai/api/v1/jobs/createTask")
        self.assertEqual(create["json"]["input"]["resolution"], "1080p")
        self.assertEqual(create["json"]["input"]["aspect_ratio"], "9:16")
        self.assertEqual(create["json"]["input"]["model"], "veo3_lite")
        self.assertEqual(session.calls[1]["url"], "https://api.kie.ai/api/v1/jobs/recordInfo")
        usage_callback.assert_awaited_once()
        usage = usage_callback.await_args.args[0]
        self.assertEqual(
            {key: value for key, value in usage.items() if key != "observed_at"},
            {
                "provider": "kie",
                "provider_task_id": "veo-1080-task",
                "model": "veo3_lite",
                "resolution": "1080p",
                "credits_consumed": 35,
                "unit": "kie_credit",
                "source": "kie_jobs_recordInfo",
            },
        )
        self.assertIsNotNone(datetime.fromisoformat(usage["observed_at"]))

    def test_model_tier_normalizer_preserves_supported_legacy_setting(self):
        self.assertEqual(veo.normalize_veo31_fast_relax_model("veo3_lite"), "veo3_lite")
        self.assertEqual(veo.normalize_veo31_fast_relax_model("fast"), "veo3_fast")
        self.assertEqual(veo.normalize_veo31_fast_relax_model("quality"), "veo3")
        self.assertEqual(veo.normalize_veo31_fast_relax_model("unknown"), "veo3_lite")
