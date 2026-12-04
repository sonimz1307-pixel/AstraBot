import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from gpt_image_26_kie import (
    GPTImage26KIEError,
    GPTImage26KIEPendingError,
    handle_gpt_image_26_kie,
)


class GPTImage26KieTests(unittest.IsolatedAsyncioTestCase):
    def make_transport(self, seen, *, task_state="success", task_result=None, create_code=200):
        def handler(request):
            seen.append(request)
            if request.url.path.endswith("/jobs/createTask"):
                return httpx.Response(200, json={"code": create_code, "msg": "success", "data": {"taskId": "task-123"}})
            if request.url.path.endswith("/jobs/recordInfo"):
                data = {"state": task_state}
                if task_result is not None:
                    data["resultJson"] = json.dumps({"resultUrls": [task_result]})
                return httpx.Response(200, json={"code": 200, "msg": "success", "data": data})
            if request.url.host == "images.example.test":
                return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nimage-bytes")
            return httpx.Response(404, json={"code": 404, "msg": "not found"})
        return httpx.MockTransport(handler)

    async def test_flare_text_to_image_uses_documented_model_and_payload(self):
        seen = []
        transport = self.make_transport(seen, task_result="https://images.example.test/result.png")
        with patch("gpt_image_26_kie.asyncio.sleep", new=AsyncMock()):
            image, extension = await handle_gpt_image_26_kie(
                "A clean product photo",
                model="gpt-image-2.6-flare",
                api_token="test-token",
                transport=transport,
            )
        self.assertTrue(image.startswith(b"\x89PNG"))
        self.assertEqual(extension, "png")
        create = seen[0]
        self.assertEqual(create.headers["Authorization"], "Bearer test-token")
        body = json.loads(create.content)
        self.assertEqual(body["model"], "gpt-image-2-6/flare-text-to-image")
        self.assertEqual(body["input"]["resolution"], "1K")
        self.assertEqual(body["input"]["quality"], "medium")
        self.assertEqual(seen[1].url.params["taskId"], "task-123")

    async def test_sunburst_image_edit_includes_reference(self):
        seen = []
        transport = self.make_transport(seen, task_result="https://images.example.test/result.png")
        with patch("gpt_image_26_kie.asyncio.sleep", new=AsyncMock()):
            await handle_gpt_image_26_kie(
                "Edit the reference",
                model="gpt-image-2.6-sunburst",
                mode="image_to_image",
                source_image_urls=["https://storage.example.test/ref.png"],
                api_token="test-token",
                transport=transport,
            )
        body = json.loads(seen[0].content)
        self.assertEqual(body["model"], "gpt-image-2-6/sunburst-image-to-image")
        self.assertEqual(body["input"]["input_urls"], ["https://storage.example.test/ref.png"])

    async def test_task_id_callback_is_called(self):
        seen = []
        callback = AsyncMock()
        transport = self.make_transport(seen, task_result="https://images.example.test/result.png")
        with patch("gpt_image_26_kie.asyncio.sleep", new=AsyncMock()):
            await handle_gpt_image_26_kie(
                "Prompt",
                model="gpt-image-2.6-flare",
                api_token="test-token",
                transport=transport,
                on_task_id=callback,
            )
        callback.assert_awaited_once_with("task-123")

    async def test_failed_task_is_terminal_error(self):
        seen = []
        transport = self.make_transport(seen, task_state="fail")
        with patch("gpt_image_26_kie.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(GPTImage26KIEError):
                await handle_gpt_image_26_kie(
                    "Prompt", model="gpt-image-2.6-flare", api_token="test-token", transport=transport
                )

    async def test_unknown_task_state_is_pending_and_not_retried_as_new_task(self):
        seen = []
        transport = self.make_transport(seen, task_state="unknown")
        with patch("gpt_image_26_kie.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(GPTImage26KIEPendingError):
                await handle_gpt_image_26_kie(
                    "Prompt", model="gpt-image-2.6-flare", api_token="test-token", transport=transport
                )
        self.assertEqual(sum(r.url.path.endswith("/jobs/createTask") for r in seen), 1)

    async def test_missing_token_and_invalid_edit_are_rejected_before_network(self):
        seen = []
        transport = self.make_transport(seen)
        with self.assertRaises(GPTImage26KIEError):
            await handle_gpt_image_26_kie("Prompt", model="gpt-image-2.6-flare", api_token="", transport=transport)
        with self.assertRaises(ValueError):
            await handle_gpt_image_26_kie(
                "Prompt", model="gpt-image-2.6-flare", mode="image_to_image", api_token="test-token", transport=transport
            )
        self.assertEqual(seen, [])


    async def test_resume_does_not_submit(self):
        seen = []
        marker = AsyncMock()
        await handle_gpt_image_26_kie(
            "Prompt", model="gpt-image-2.6-flare", api_token="test-token",
            transport=self.make_transport(seen, task_result="https://images.example.test/result.png"),
            resume_task_id="saved-task", before_submit=marker,
        )
        marker.assert_not_awaited()
        self.assertEqual(seen[0].url.params["taskId"], "saved-task")
        self.assertFalse(any(r.method == "POST" for r in seen))

    async def test_marker_precedes_post_and_timeout_is_pending(self):
        marker = AsyncMock()
        seen = []
        def handler(request):
            marker.assert_awaited_once()
            seen.append(request)
            raise httpx.ReadTimeout("simulated lost response", request=request)
        with self.assertRaises(GPTImage26KIEPendingError):
            await handle_gpt_image_26_kie(
                "Prompt", model="gpt-image-2.6-flare", api_token="test-token",
                transport=httpx.MockTransport(handler), before_submit=marker,
            )
        self.assertEqual(len(seen), 1)

    async def test_marker_failure_prevents_post(self):
        seen = []
        with self.assertRaises(RuntimeError):
            await handle_gpt_image_26_kie(
                "Prompt", model="gpt-image-2.6-flare", api_token="test-token",
                transport=self.make_transport(seen),
                before_submit=AsyncMock(side_effect=RuntimeError("storage unavailable")),
            )
        self.assertEqual(seen, [])

    async def test_poll_transport_failure_preserves_task(self):
        def handler(request):
            raise httpx.ReadTimeout("simulated polling outage", request=request)
        with self.assertRaises(GPTImage26KIEPendingError):
            await handle_gpt_image_26_kie(
                "Prompt", model="gpt-image-2.6-flare", api_token="test-token",
                transport=httpx.MockTransport(handler), resume_task_id="saved-task",
            )

    async def test_success_without_result_is_pending(self):
        with self.assertRaises(GPTImage26KIEPendingError):
            await handle_gpt_image_26_kie(
                "Prompt", model="gpt-image-2.6-flare", api_token="test-token",
                transport=self.make_transport([]), resume_task_id="saved-task",
            )


if __name__ == "__main__":
    unittest.main()
