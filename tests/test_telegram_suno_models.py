import unittest
from unittest.mock import AsyncMock, Mock, patch

import worker_switchx as worker


class TelegramSunoModelTests(unittest.IsolatedAsyncioTestCase):
    async def run_music_job(self, settings):
        response = Mock()
        response.json.return_value = {"code": 200, "data": {"taskId": "fixture"}}
        http_client = AsyncMock()
        http_client.__aenter__.return_value = http_client
        http_client.post.return_value = response
        poll = AsyncMock(return_value={"data": {"status": "SUCCESS"}})
        refund = Mock()
        with (
            patch.object(worker, "SUNOAPI_API_KEY", "fixture-key"),
            patch.object(worker, "SUNOAPI_CALLBACK_URL", "https://example.test/callback"),
            patch.object(worker.httpx, "AsyncClient", return_value=http_client),
            patch.object(worker, "sunoapi_poll_task", poll),
            patch.object(worker, "tg_send_message", AsyncMock(return_value=None)),
            patch.object(worker, "_refund_tokens_once", refund),
        ):
            await worker.handle_music_job({
                "job_id": "test-music",
                "type": "music_suno",
                "chat_id": 42,
                "user_id": 42,
                "charge_tokens": 2,
                "settings": settings,
            })
        return http_client.post, poll, refund

    async def test_v6_models_reach_provider_with_the_selected_version(self):
        for model in ("V6", "V6_MINI", "V6_WILD"):
            with self.subTest(model=model):
                post, poll, refund = await self.run_music_job({
                    "suno_model": model,
                    "mv": "chirp-crow",
                    "gpt_description_prompt": "Quiet acoustic guitar",
                    "title": "Title entered in both modes",
                })
                post.assert_awaited_once()
                poll.assert_awaited_once()
                refund.assert_not_called()
                payload = post.await_args.kwargs["json"]
                self.assertEqual(payload["model"], model)
                self.assertEqual(payload["prompt"], "Quiet acoustic guitar")
                self.assertFalse(payload["customMode"])
                self.assertTrue(payload["style"])
                self.assertNotIn("title", payload)

    async def test_v6_lyrics_use_the_lyrics_field_and_keep_custom_title(self):
        post, _, refund = await self.run_music_job({
            "suno_model": "V6_WILD",
            "music_mode": "custom",
            "prompt": "By the old river",
            "title": "The River",
        })
        post.assert_awaited_once()
        refund.assert_not_called()
        payload = post.await_args.kwargs["json"]
        self.assertEqual(payload["lyrics"], "By the old river")
        self.assertEqual(payload["title"], "The River")
        self.assertNotIn("prompt", payload)

    async def test_existing_queue_items_keep_legacy_model_selection(self):
        for mv, model in (("chirp-crow", "V4_5ALL"), ("v4.5", "V4_5ALL"), ("v5", "V5"), ("v4", "V4")):
            with self.subTest(mv=mv):
                post, _, refund = await self.run_music_job({"mv": mv})
                post.assert_awaited_once()
                self.assertEqual(post.await_args.kwargs["json"]["model"], model)
                refund.assert_not_called()

    async def test_unknown_explicit_model_refunds_instead_of_starting_legacy_model(self):
        post, poll, refund = await self.run_music_job({"suno_model": "unknown"})
        post.assert_not_awaited()
        poll.assert_not_awaited()
        refund.assert_called_once()
        self.assertEqual(refund.call_args.args, (42, 2))
        self.assertEqual(refund.call_args.kwargs["ref_id"], "test-music")
