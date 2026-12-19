from __future__ import annotations

import unittest
from unittest.mock import patch

import kling45_kie


class _Response:
    status_code = 200
    text = ""
    def __init__(self, payload):
        self.payload = payload
    def json(self):
        return self.payload


class Kling45KieContractTests(unittest.TestCase):
    def test_prompt_validation_enforces_documented_weighted_character_budget(self):
        self.assertEqual(kling45_kie.normalize_kling45_prompt("A cinematic scene"), "A cinematic scene")
        self.assertEqual(kling45_kie.normalize_kling45_prompt("Привет"), "Привет")
        with self.assertRaises(kling45_kie.Kling45KieError):
            kling45_kie.normalize_kling45_prompt("A" * 52001)
        with self.assertRaises(kling45_kie.Kling45KieError):
            kling45_kie.normalize_kling45_prompt("Ж" * 22001)
        with self.assertRaises(kling45_kie.Kling45KieError):
            kling45_kie.normalize_kling45_prompt("   ")

    def test_duration_and_resolution_validation(self):
        self.assertEqual(kling45_kie.normalize_kling45_duration(45), 45)
        self.assertEqual(kling45_kie.normalize_kling45_resolution("1080p"), "1080p")
        with self.assertRaises(kling45_kie.Kling45KieError):
            kling45_kie.normalize_kling45_duration(46)
        for invalid in (5.5, "5.5", float("nan"), float("inf")):
            with self.subTest(duration=invalid):
                with self.assertRaises(kling45_kie.Kling45KieError):
                    kling45_kie.normalize_kling45_duration(invalid)
        with self.assertRaises(kling45_kie.Kling45KieError):
            kling45_kie.normalize_kling45_resolution("4k")

    def test_text_to_video_payload_uses_documented_model_id(self):
        async def fake_post(self, url, **kwargs):
            assert url.endswith("/api/v1/jobs/createTask")
            assert kwargs["json"]["model"] == "kling-4.5-preview/text-to-video"
            assert kwargs["json"]["input"]["duration"] == 10
            assert kwargs["json"]["input"]["resolution"] == "1080p"
            return _Response({"code": 200, "data": {"taskId": "task-123"}})
        with patch("kling45_kie.KIE_API_TOKEN", "test-token"), patch("kling45_kie.httpx.AsyncClient.post", new=fake_post):
            import asyncio
            result = asyncio.run(kling45_kie.create_kling45_task(prompt="A cinematic scene", duration=10))
        self.assertEqual(kling45_kie.extract_kie_task_id(result), "task-123")

    def test_image_to_video_requires_start_frame_and_uses_documented_fields(self):
        async def fake_post(self, url, **kwargs):
            payload = kwargs["json"]
            assert payload["model"] == "kling-4.5-preview/image-to-video"
            assert payload["input"]["first_frame_url"] == "https://cdn.example/start.png"
            assert payload["input"]["last_frame_url"] == "https://cdn.example/end.png"
            return _Response({"code": 200, "data": {"taskId": "task-456"}})
        with patch("kling45_kie.KIE_API_TOKEN", "test-token"), patch("kling45_kie.httpx.AsyncClient.post", new=fake_post):
            import asyncio
            result = asyncio.run(kling45_kie.create_kling45_task(
                prompt="Animate this frame", duration=5,
                start_frame_url="https://cdn.example/start.png",
                end_frame_url="https://cdn.example/end.png",
            ))
        self.assertEqual(kling45_kie.extract_kie_task_id(result), "task-456")

    def test_unknown_submission_is_pending_not_terminal_failure(self):
        async def fake_post(self, url, **kwargs):
            raise TimeoutError("simulated timeout")
        with patch("kling45_kie.KIE_API_TOKEN", "test-token"), patch("kling45_kie.httpx.AsyncClient.post", new=fake_post):
            import asyncio
            with self.assertRaises(kling45_kie.Kling45TaskPendingError):
                asyncio.run(kling45_kie.create_kling45_task(prompt="A scene", duration=5))

    def test_server_error_submission_is_pending_not_refunded_or_retried(self):
        async def fake_post(self, url, **kwargs):
            response = _Response({"error": "gateway timeout"})
            response.status_code = 502
            return response
        with patch("kling45_kie.KIE_API_TOKEN", "test-token"), patch("kling45_kie.httpx.AsyncClient.post", new=fake_post):
            import asyncio
            with self.assertRaises(kling45_kie.Kling45TaskPendingError):
                asyncio.run(kling45_kie.create_kling45_task(prompt="A scene", duration=5))

    def test_task_status_normalization(self):
        result = kling45_kie.normalize_kling45_task({
            "data": {"taskId": "t1", "state": "success", "resultJson": '{"resultUrls":["https://cdn.example/video.mp4"]}'}
        })
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["video_url"], "https://cdn.example/video.mp4")


if __name__ == "__main__":
    unittest.main()
