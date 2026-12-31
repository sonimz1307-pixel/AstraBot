"""Offline moderation checks for the MAGI/Muse queue used by both channels."""

import os
import unittest
from unittest.mock import AsyncMock, patch

import magi2_workspace as jobs
import seedance_standard_toapis as transport
import video_moderation as moderation
from app.routers import web_workspace_api as workspace


class MagiMuseModerationTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(hasattr(jobs, "_refund"), "Refund settlement is handled by AstraBot-Gen")
    async def test_refusal_is_terminal_and_returns_exact_queued_price(self):
        for model in (jobs.magi2.MODEL, jobs.magi2.MODEL_25, jobs.muse.MODEL):
            for telegram_chat_id in (None, 42):
                with self.subTest(model=model, telegram_chat_id=telegram_chat_id):
                    fields = {"duration": 5, "resolution": "720p"}
                    tokens = 2 if model == jobs.muse.MODEL else 7
                    with (
                        patch.dict(os.environ, {transport.PROFILES[model].key_env: "offline"}),
                        patch.object(jobs.shutil, "which", return_value="fixture"),
                        patch.object(jobs.magi2, "queued_token_price", return_value=tokens),
                        patch.object(workspace, "get_workspace_generation_row", return_value={
                            "model": model, "status": "queued",
                        }),
                        patch.object(jobs, "_settle", return_value="charged"),
                        patch.object(transport, "run", AsyncMock(side_effect=transport.ToAPIsFailed("blocked"))) as run,
                        patch.object(jobs, "_refund", AsyncMock()) as refund,
                        patch.object(jobs, "_archive_exact_video", AsyncMock()) as publish,
                    ):
                        await jobs.process({
                            "generation_id": "fixture", "user_id": 42, "request": fields,
                            "model": model, "cost_tokens": tokens, "telegram_chat_id": telegram_chat_id,
                        })
                    run.assert_awaited_once()
                    refund.assert_awaited_once()
                    self.assertEqual(refund.await_args.args[1:4], (42, "fixture", tokens))
                    publish.assert_not_awaited()

    async def test_provider_success_still_requires_video_approval(self):
        with (
            patch.object(transport, "_query", AsyncMock(return_value={"id": "tsk_vid_fixture", "status": "completed"})),
            patch.object(transport, "_media_url", return_value="https://files2.toapis.xyz/fixture.mp4"),
            patch.object(moderation, "review_delivery", AsyncMock(
                side_effect=moderation.VideoModerationDenied("blocked"))) as check,
        ):
            with self.assertRaisesRegex(transport.ToAPIsFailed, "blocked"):
                await transport._wait(None, "tsk_vid_fixture", polls=1)
        check.assert_awaited_once_with("https://files2.toapis.xyz/fixture.mp4")
