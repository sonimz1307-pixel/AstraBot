import unittest
from unittest.mock import AsyncMock, patch

import seedance_25_kie as seedance
import wan3_kie as wan


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self):
        return self.payload


class _RecordingHttpxClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def request(self, method, url, *, headers=None, json=None, params=None):
        self.calls.append({
            "method": method,
            "url": url,
            "headers": headers,
            "json": json,
            "params": params,
        })
        if not self.responses:
            raise AssertionError("Unexpected provider HTTP request")
        return self.responses.pop(0)


class Seedance25KieTransportContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_text_to_video_sends_create_task_payload_and_persists_task_id(self):
        client = _RecordingHttpxClient([
            _FakeResponse({"code": 200, "data": {"taskId": "seedance-fixture-task"}})
        ])
        callback = AsyncMock()
        with (
            patch.object(seedance, "KIE_API_BASE", "https://api.kie.ai"),
            patch.object(seedance, "KIE_API_TOKEN", "offline-fixture-token"),
            patch.object(seedance.httpx, "AsyncClient", return_value=client),
            patch.object(seedance, "wait_seedance25_task", new=AsyncMock(
                return_value="https://cdn.fixture.test/seedance.mp4"
            )) as poll,
        ):
            result = await seedance.run_seedance25_text_to_video(
                model="seedance25-720p",
                prompt="Fixture Seedance prompt",
                duration=5,
                aspect_ratio="16:9",
                on_task_id=callback,
            )

        self.assertEqual(result, "https://cdn.fixture.test/seedance.mp4")
        self.assertEqual(len(client.calls), 1)
        create = client.calls[0]
        self.assertEqual(create["method"], "POST")
        self.assertEqual(create["url"], "https://api.kie.ai/api/v1/jobs/createTask")
        self.assertEqual(create["headers"]["Authorization"], "Bearer offline-fixture-token")
        self.assertEqual(create["json"]["model"], seedance.SEEDANCE25_MODEL_ID)
        self.assertEqual(create["json"]["input"]["prompt"], "Fixture Seedance prompt")
        self.assertEqual(create["json"]["input"]["duration"], 5)
        self.assertEqual(create["json"]["input"]["output_format"], "mp4")
        callback.assert_awaited_once_with("seedance-fixture-task")
        poll.assert_awaited_once_with("seedance-fixture-task")

    async def test_record_info_reads_existing_task_and_extracts_result_url(self):
        client = _RecordingHttpxClient([
            _FakeResponse({
                "code": 200,
                "data": {
                    "state": "success",
                    "resultJson": '{"resultUrls":["https://cdn.fixture.test/seedance-result.mp4"]}',
                },
            })
        ])
        with (
            patch.object(seedance, "KIE_API_BASE", "https://api.kie.ai"),
            patch.object(seedance, "KIE_API_TOKEN", "offline-fixture-token"),
            patch.object(seedance.httpx, "AsyncClient", return_value=client),
        ):
            result = await seedance.wait_seedance25_task("seedance-existing-task")

        self.assertEqual(result, "https://cdn.fixture.test/seedance-result.mp4")
        self.assertEqual(client.calls[0]["method"], "GET")
        self.assertEqual(client.calls[0]["url"], "https://api.kie.ai/api/v1/jobs/recordInfo")
        self.assertEqual(client.calls[0]["params"], {"taskId": "seedance-existing-task"})


class Wan3KieTransportContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_video_generation_sends_payload_and_persists_task_id(self):
        client = _RecordingHttpxClient([
            _FakeResponse({"code": 200, "data": {"taskId": "wan3-fixture-task"}})
        ])
        callback = AsyncMock()
        with (
            patch.object(wan, "KIE_API_BASE", "https://api.kie.ai"),
            patch.object(wan, "KIE_API_TOKEN", "offline-fixture-token"),
            patch.object(wan.httpx, "AsyncClient", return_value=client),
            patch.object(wan, "wait_wan3_task", new=AsyncMock(
                return_value="https://cdn.fixture.test/wan3.mp4"
            )) as poll,
        ):
            result = await wan.run_wan3_video(
                user_id=11,
                prompt="Fixture Wan prompt",
                resolution="720p",
                duration=5,
                aspect_ratio="16:9",
                audio=False,
                seed=123,
                reference_image_urls=["https://storage.fixture.test/reference.jpg"],
                on_task_id=callback,
            )

        self.assertEqual(result, "https://cdn.fixture.test/wan3.mp4")
        self.assertEqual(len(client.calls), 1)
        create = client.calls[0]
        self.assertEqual(create["method"], "POST")
        self.assertEqual(create["url"], "https://api.kie.ai/api/v1/jobs/createTask")
        self.assertEqual(create["headers"]["Authorization"], "Bearer offline-fixture-token")
        self.assertEqual(create["json"]["model"], wan.WAN3_MODEL_ID)
        payload = create["json"]["input"]
        self.assertEqual(payload["prompt"], "Fixture Wan prompt")
        self.assertEqual(payload["resolution"], "720P")
        self.assertEqual(payload["duration"], 5)
        self.assertFalse(payload["audio"])
        self.assertEqual(payload["seed"], 123)
        self.assertEqual(payload["reference_image_urls"], ["https://storage.fixture.test/reference.jpg"])
        callback.assert_awaited_once_with("wan3-fixture-task")
        poll.assert_awaited_once_with("wan3-fixture-task")

    async def test_record_info_reads_existing_task_and_extracts_result_url(self):
        client = _RecordingHttpxClient([
            _FakeResponse({
                "code": 200,
                "data": {
                    "state": "success",
                    "resultJson": {"resultUrls": ["https://cdn.fixture.test/wan3-result.mp4"]},
                },
            })
        ])
        with (
            patch.object(wan, "KIE_API_BASE", "https://api.kie.ai"),
            patch.object(wan, "KIE_API_TOKEN", "offline-fixture-token"),
            patch.object(wan.httpx, "AsyncClient", return_value=client),
        ):
            result = await wan.wait_wan3_task("wan3-existing-task")

        self.assertEqual(result, "https://cdn.fixture.test/wan3-result.mp4")
        self.assertEqual(client.calls[0]["method"], "GET")
        self.assertEqual(client.calls[0]["url"], "https://api.kie.ai/api/v1/jobs/recordInfo")
        self.assertEqual(client.calls[0]["params"], {"taskId": "wan3-existing-task"})


if __name__ == "__main__":
    unittest.main()
