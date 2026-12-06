import unittest
from unittest.mock import AsyncMock, patch

import grok_video_replicate as grok


class GrokVideoTests(unittest.IsolatedAsyncioTestCase):
    photo_url = "https://storage.example/frame.jpg"

    async def test_uploaded_frame_uses_only_url_for_both_models(self):
        cases = (
            (grok.run_grok_image_to_video, grok.KIE_GROK_IMAGE_MODEL, "6"),
            (grok.run_grok15_image_to_video, grok.KIE_GROK15_MODEL, 5),
        )
        for generate, model, expected_duration in cases:
            with (
                self.subTest(model=model),
                patch.object(grok, "_run_grok_kie") as create,
                patch.object(grok, "upload_grok_input_image") as upload,
            ):
                await generate(user_id=1, prompt="Move the camera", image_url=self.photo_url)
                upload.assert_not_called()
                create.assert_awaited_once()
                self.assertEqual(create.await_args.kwargs["task_model"], model)
                inputs = create.await_args.kwargs["input_payload"]
                self.assertEqual(inputs["image_urls"], [self.photo_url])
                self.assertNotIn("task_id", inputs)
                self.assertEqual(inputs["duration"], expected_duration)

    async def test_raw_photo_is_still_uploaded(self):
        photo = b"\xff\xd8\xff"
        with (
            patch.object(grok, "upload_grok_input_image", return_value=self.photo_url) as upload,
            patch.object(grok, "_run_grok_kie") as create,
        ):
            await grok.run_grok_image_to_video(
                user_id=1, prompt="Pan left", image_bytes=photo, filename_hint="frame.jpg"
            )
            upload.assert_called_once_with(user_id=1, image_bytes=photo, filename_hint="frame.jpg")
            self.assertEqual(create.await_args.kwargs["input_payload"]["image_urls"], [self.photo_url])

    async def test_missing_frame_and_invalid_preview_upload_fail_before_create(self):
        with patch.object(grok, "_run_grok_kie") as create:
            for generate in (grok.run_grok_image_to_video, grok.run_grok15_image_to_video):
                with self.subTest(generate=generate.__name__), self.assertRaises(grok.GrokVideoError):
                    await generate(user_id=1, prompt="Zoom in", image_url="  ")
            with self.assertRaises(grok.GrokVideoError):
                await grok.run_grok15_image_to_video(user_id=1, prompt="Pan", image_bytes=b"GIF89a")
            create.assert_not_awaited()

    async def test_callback_and_resume_task_id_are_forwarded(self):
        callback = AsyncMock()
        with patch.object(grok, "_run_grok_kie") as create:
            await grok.run_grok15_image_to_video(
                user_id=1, prompt="Move", image_url=self.photo_url,
                on_task_id=callback, resume_task_id="existing-task",
            )
        self.assertIs(create.await_args.kwargs["on_task_id"], callback)
        self.assertEqual(create.await_args.kwargs["resume_task_id"], "existing-task")
