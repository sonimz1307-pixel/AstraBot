"""Offline checks for the shared Seedance 2.5 moderation boundary."""

import os
import unittest
from unittest.mock import AsyncMock, patch

import seedance_25_kie as seedance
import seedance_standard_toapis as toapis
import video_moderation as moderation


class VideoModerationTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_denial_does_not_start_telegram_generation_and_refunds_original_debit(self):
        from app.services import workspace_worker_jobs as jobs

        with (
            patch.dict(os.environ, {
                "NABEX_VIDEO_MODERATION_ENABLED": "1",
                "NABEX_MODERATION_TEXT_MODE": "local_rules",
                "NABEX_MODERATION_OPENAI_KEY": "",
            }),
            patch.object(moderation.httpx, "AsyncClient") as external,
            patch.object(jobs, "run_gemini_omni_video", AsyncMock()) as submit,
            patch.object(jobs, "_tg_send_video_url", AsyncMock()) as deliver,
            patch.object(jobs, "_tg_send_message", AsyncMock()) as notice,
            patch.object(jobs, "add_tokens") as balance,
            patch("billing_db.get_balance", return_value=30),
        ):
            job = {"prompt": "Сделай порнографический ролик", "chat_id": 42, "user_id": 42,
                   "resolution": "4k", "charge_tokens": 17, "charge_ref_id": "original-debit"}
            await jobs.process_tg_omni_flash_video_job(job)
            await jobs.process_tg_omni_flash_video_job(job)
        external.assert_not_called()
        submit.assert_not_awaited()
        deliver.assert_not_awaited()
        self.assertEqual(notice.await_count, 2)
        self.assertEqual(balance.call_count, 2)
        first, retry = balance.call_args_list
        self.assertEqual(first.args, (42, 17))
        self.assertEqual(first.kwargs["ref_id"], "original-debit")
        self.assertEqual(first.kwargs["ledger_id"], retry.kwargs["ledger_id"])

    async def test_local_rules_review_without_network_or_key(self):
        with (
            patch.dict(os.environ, {"NABEX_MODERATION_TEXT_MODE": "local_rules", "NABEX_MODERATION_OPENAI_KEY": ""}),
            patch.object(moderation.httpx, "AsyncClient") as client,
        ):
            for prompt in ("Сделай порнографический ролик", "Create an explicit sexual scene",
                           "Сделай порнофильм", "Create a pornographic video with a face swap"):
                with self.subTest(prompt=prompt), self.assertRaises(moderation.VideoModerationDenied):
                    await moderation.review_prompt(prompt)
            for prompt in ("Сними робота в снежной долине", "Make a scene about health education",
                           "Сделай видео о закате", "Make an explicit color gradient",
                           "Пара целуется без порнографических сцен", "Two adults kiss without an explicit sex scene"):
                await moderation.review_prompt(prompt)
        client.assert_not_called()

    async def test_flagged_prompt_stops_and_unavailable_response_fails_closed(self):
        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"results": [{"categories": {"sexual": True, "sexual/minors": False}}]}

        with (
            patch.dict(os.environ, {
                "NABEX_MODERATION_TEXT_MODE": "openai",
                "NABEX_MODERATION_OPENAI_KEY": "local-test-key",
            }),
            patch.object(moderation.httpx, "AsyncClient") as client,
        ):
            session = client.return_value.__aenter__.return_value
            session.post = AsyncMock(return_value=Response())
            with self.assertRaisesRegex(moderation.VideoModerationDenied, "отклонила"):
                await moderation.review_prompt("Synthetic fixture")
            session.post.side_effect = moderation.httpx.ConnectError("offline fixture")
            with self.assertRaisesRegex(moderation.VideoModerationDenied, "недоступна"):
                await moderation.review_prompt("Synthetic fixture")

    async def test_explicit_scene_stops_before_external_call(self):
        with patch.object(moderation.httpx, "AsyncClient") as client:
            with self.assertRaises(moderation.VideoModerationDenied):
                await moderation.review_prompt("Make an explicit sex scene.")
        client.assert_not_called()

    async def test_blocked_kie_request_never_submits(self):
        with (
            patch.object(moderation, "review_request", AsyncMock(
                side_effect=moderation.VideoModerationDenied("blocked"))),
            patch.object(seedance, "_request_json", AsyncMock()) as request,
        ):
            with self.assertRaisesRegex(seedance.Seedance25TaskFailedError, "blocked"):
                await seedance._run_task(input_payload={"prompt": "fixture"})
        request.assert_not_awaited()

    async def test_blocked_toapis_request_is_terminal_before_submission(self):
        import queue_redis

        redis = AsyncMock()
        redis.get.return_value = None
        redis.eval.return_value = 1
        with (
            patch.dict(os.environ, {"NABEX_SEEDANCE25_MODERATION_ENABLED": "1"}),
            patch.object(queue_redis, "get_redis", AsyncMock(return_value=redis)),
            patch.object(moderation, "review_request", AsyncMock(
                side_effect=moderation.VideoModerationDenied("blocked"))),
            patch.object(toapis, "_client") as client,
            patch.object(seedance, "_request_json", AsyncMock()) as kie,
        ):
            with self.assertRaisesRegex(seedance.Seedance25TaskFailedError, "blocked"):
                await seedance._run_task(input_payload={
                    "prompt": "fixture", "resolution": "720p", "duration": 5,
                    "aspect_ratio": "16:9", "generate_audio": True,
                }, toapis_job_id="fixture")
        redis.eval.assert_awaited_once()
        client.assert_not_called()
        kie.assert_not_awaited()

    async def test_resumed_output_denial_is_terminal(self):
        url = "https://files2.toapis.xyz/test.mp4"
        with (
            patch.object(toapis, "resume", AsyncMock(return_value=url)) as resume,
            patch.object(moderation, "review_result", AsyncMock(
                side_effect=moderation.VideoModerationDenied("unsafe video"))) as check,
            patch.object(toapis, "run", AsyncMock()) as submit,
        ):
            with self.assertRaisesRegex(seedance.Seedance25TaskFailedError, "unsafe video"):
                await seedance.wait_seedance25_toapis_task("tsk_vid_fixture", "720p")
        resume.assert_awaited_once()
        check.assert_awaited_once_with(url)
        submit.assert_not_awaited()

    async def test_review_of_approved_result_returns_url(self):
        url = "https://files2.toapis.xyz/test.mp4"
        with (
            patch.dict(os.environ, {"NABEX_SEEDANCE25_MODERATION_ENABLED": "1"}),
            patch.object(moderation, "review_media", AsyncMock()) as check,
        ):
            self.assertEqual(await moderation.review_result(url), url)
        check.assert_awaited_once_with(url, video=True)

    async def test_out_of_scope_hosts_fail_closed(self):
        with patch.object(moderation.httpx, "AsyncClient") as client:
            with self.assertRaises(moderation.VideoModerationDenied):
                await moderation.review_media("https://files2.toapis.xyz.invalid/test.mp4", video=True)
        client.assert_not_called()

    async def test_telegram_denial_refunds_exact_charge_and_does_not_deliver(self):
        import worker_redactor as worker

        job = {"job_id": "fixture", "chat_id": 42, "user_id": 42,
               "charge_tokens": 24, "charge_ref_id": "original-debit"}
        with (
            patch.object(worker, "get_reliable_job_state", AsyncMock(return_value={})),
            patch.object(worker, "_seedance25_load_task_id_from_ledger", return_value=""),
            patch.object(worker, "run_seedance25_text_to_video", AsyncMock(
                side_effect=seedance.Seedance25TaskFailedError("unsafe video"))),
            patch.object(worker, "set_reliable_job_state", AsyncMock()),
            patch.object(worker, "_seedance25_refund_once", AsyncMock()) as refund,
            patch.object(worker, "_seedance25_finalize_tg_failure", AsyncMock()) as fail,
            patch.object(worker, "tg_send_video_url", AsyncMock()) as deliver,
        ):
            await worker._handle_seedance25(job)
        refund.assert_awaited_once()
        self.assertEqual(refund.await_args.args[:4], (
            42, 24, "seedance25_video_refund", "original-debit",
        ))
        fail.assert_awaited_once()
        deliver.assert_not_awaited()

    async def test_workspace_denial_refunds_exact_charge_and_does_not_publish(self):
        from app.routers import web_workspace_api as workspace

        with (
            patch.object(workspace, "supabase", None),
            patch.object(workspace, "run_seedance25_text_to_video", AsyncMock(
                side_effect=seedance.Seedance25TaskFailedError("unsafe video"))),
            patch.object(workspace, "_mark_workspace_generation_failed") as fail,
            patch.object(workspace, "_workspace_seedance25_refund_once", AsyncMock()) as refund,
            patch.object(workspace, "_finalize_workspace_generation_from_url", AsyncMock()) as publish,
        ):
            ok = await workspace._run_workspace_video_job(
                generation_id="fixture", user_id=42, provider="seedance25",
                model="seedance25-720p", mode="text_to_video", prompt="fixture",
                duration=5, resolution="720p", aspect_ratio="16:9", enable_audio=True,
                quality="pro", provider_mode="normal", start_frame=None, end_frame=None,
                last_frame=None, avatar_image=None, motion_video=None,
                reference_images=[], reference_audio_clips=[], reference_video_clips=[],
                charge_tokens=24, charge_ref_id="original-debit",
            )
        self.assertFalse(ok)
        fail.assert_called_once()
        refund.assert_awaited_once()
        self.assertEqual(refund.await_args.kwargs["tokens"], 24)
        self.assertEqual(refund.await_args.kwargs["ref_id"], "original-debit")
        publish.assert_not_awaited()

    async def test_workspace_grok_review_denial_refunds_before_or_after_provider(self):
        from app.routers import web_workspace_api as workspace

        for at_input in (True, False):
            with self.subTest(at_input=at_input):
                blocked = moderation.VideoModerationDenied("blocked")
                with (
                    patch.object(workspace, "supabase", None),
                    patch.object(moderation, "review_input", AsyncMock(side_effect=blocked if at_input else None)),
                    patch.object(moderation, "review_delivery", AsyncMock(side_effect=None if at_input else blocked)),
                    patch.object(workspace, "run_grok_text_to_video", AsyncMock(return_value="https://fixture.invalid/video")) as run,
                    patch.object(workspace, "_mark_workspace_generation_failed") as fail,
                    patch.object(workspace, "add_tokens") as balance,
                    patch.object(workspace, "_finalize_workspace_generation_from_url", AsyncMock()) as publish,
                ):
                    ok = await workspace._run_workspace_video_job(
                        generation_id="fixture", user_id=42, provider="grok",
                        model="grok-video", mode="text_to_video", prompt="fixture",
                        duration=5, resolution="720p", aspect_ratio="16:9", enable_audio=True,
                        quality="pro", provider_mode="normal", start_frame=None, end_frame=None,
                        last_frame=None, avatar_image=None, motion_video=None,
                        reference_images=[], reference_audio_clips=[], reference_video_clips=[],
                        charge_tokens=13, charge_ref_id="original-debit",
                    )
                self.assertFalse(ok)
                fail.assert_called_once_with("fixture", "blocked\nВозвращено токенов: 13.", error_code="content_policy_rejected")
                self.assertEqual(run.await_count, 0 if at_input else 1)
                balance.assert_called_once()
                self.assertEqual(balance.call_args.args, (42, 13))
                publish.assert_not_awaited()

    async def test_kling4_result_callback_rejects_without_exposing_url(self):
        from app.services import kling4_service as kling

        with (
            patch.object(kling, "verify_task"),
            patch.object(kling, "result_url", return_value="https://fixture.invalid/video"),
            patch.object(moderation, "review_delivery", AsyncMock(
                side_effect=moderation.VideoModerationDenied("blocked"))),
            patch.object(kling, "rpc") as settle,
        ):
            await kling.settle_from_info({"id": "fixture"}, {"state": "success"})
        settle.assert_called_once_with("finish", job_id="fixture", outcome="failed", result_url=None, error="blocked")

    async def test_telegram_google_4k_refuses_download_link_and_refunds_full_amount(self):
        from app.services import workspace_worker_jobs as jobs

        with (
            patch.object(moderation, "review_input", AsyncMock()),
            patch.object(moderation, "review_delivery", AsyncMock(
                side_effect=moderation.VideoModerationDenied("blocked"))),
            patch.object(jobs, "run_gemini_omni_video", AsyncMock(
                return_value="https://fixture.invalid/blocked.mp4")),
            patch.object(jobs, "_tg_send_video_url", AsyncMock()) as deliver,
            patch.object(jobs, "_tg_send_message", AsyncMock()) as notice,
            patch.object(jobs, "add_tokens") as balance,
            patch("billing_db.get_balance", return_value=30),
        ):
            await jobs.process_tg_omni_flash_video_job({
                "prompt": "fixture", "chat_id": 42, "user_id": 42, "resolution": "4k",
                "charge_tokens": 17, "charge_ref_id": "original-debit",
            })
        balance.assert_called_once()
        self.assertEqual(balance.call_args.args, (42, 17))
        deliver.assert_not_awaited()
        notice.assert_awaited_once_with(42, "❌ blocked\nВозвращено токенов: 17.\nБаланс NABEX: 30 ток.")
