"""Offline Workspace -> Redis Stream -> Seedance Worker integration test.

Uses a real disposable Redis instance and a fake KIE response. It never calls
KIE, Telegram, production storage, Supabase, or real billing.
"""
import asyncio
import json
import os
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from starlette.datastructures import FormData
import httpx

import queue_redis
import redactor_pause
import seedance_standard_toapis
import worker_redactor
from app.routers import web_workspace_api
from app.services import workspace_worker_jobs


class FakeUpload:
    filename = "reference.png"
    content_type = "image/png"
    content = b"\x89PNG\r\n\x1a\nseedance-e2e-fixture"
    size = len(content)

    async def read(self):
        return self.content


class FakeRequest:
    def __init__(self, fields):
        self.fields = fields

    async def form(self):
        return FormData(list(self.fields))


class Seedance25WorkspaceQueueE2ETests(unittest.IsolatedAsyncioTestCase):
    async def test_workspace_omni_reference_reaches_seedance_worker_via_real_redis(self):
        await self._check_workspace_route("seedance25-720p", "720p")

    async def test_seedance26_qualities_reach_toapis_via_real_redis_without_duplicate_debits(self):
        for quality in ("720p", "1080p", "4k"):
            with self.subTest(quality=quality):
                await self._check_workspace_route(f"seedance26-{quality}", quality)

    async def _check_workspace_route(self, model, quality):
        redis_url = os.getenv("NABEX_TEST_REDIS_URL", "").strip()
        if not redis_url:
            self.skipTest("NABEX_TEST_REDIS_URL is not configured for this isolated CI test")

        queue_name = "seedance25-e2e-" + uuid4().hex
        client_request_id = "seedance25-e2e-client-request-001"
        generation_id = web_workspace_api._workspace_seedance25_submission_ids(123, client_request_id)[0]
        upload_url = "https://storage.example.invalid/seedance25-reference.png"
        toapis = model.startswith("seedance26-")
        result_url = ("https://files.toapis.com/seedance26-test.mp4" if toapis
                      else "https://provider.example.invalid/seedance25-result.mp4")
        expected_task_id = "tsk_vid_seedance26fixture" if toapis else "kie-task-offline-e2e-001"
        provider_posts = []

        enqueued_jobs = []
        dequeued_jobs = []
        state_updates = []
        generation_updates = []
        ack_results = []
        stored_generations = {}
        real_ack = worker_redactor.ack_reliable_job

        def fake_insert_generation(row):
            stored_generations[str(row.get("id") or "")] = dict(row)
            return str(row.get("id") or "")

        def fake_get_generation(_user_id, requested_id):
            return stored_generations.get(str(requested_id or ""))

        async def capture_ack(**kwargs):
            result = await real_ack(**kwargs)
            ack_results.append(bool(result))
            return result

        async def capture_enqueue(job, *, queue_name, **kwargs):
            enqueued_jobs.append(dict(job))
            return await queue_redis.enqueue_reliable_job(job, queue_name=queue_name, **kwargs)

        async def dequeue_one_then_stop(**kwargs):
            if dequeued_jobs:
                raise asyncio.CancelledError()
            job = await queue_redis.dequeue_reliable_job(**kwargs)
            dequeued_jobs.append(job)
            return job

        async def capture_state_update(**kwargs):
            state_updates.append(dict(kwargs.get("updates") or {}))
            return await queue_redis.set_reliable_job_state(**kwargs)

        async def fake_kie_submit(**kwargs):
            await kwargs["on_task_id"](expected_task_id)
            return result_url

        def fake_toapis(request):
            if request.method == "POST":
                self.assertEqual(str(request.url), seedance_standard_toapis.API_URL)
                provider_posts.append(json.loads(request.content))
                return httpx.Response(200, json={"id": expected_task_id})
            self.assertTrue(request.url.path.endswith("/" + expected_task_id))
            return httpx.Response(200, json={
                "id": expected_task_id, "status": "completed", "result": {"data": [{"url": result_url}]},
            })

        request = FakeRequest([
            ("provider", "seedance25"),
            ("model", model),
            ("mode", "omni_reference"),
            ("prompt", "A calm cinematic landscape."),
            ("duration", "5"),
            ("resolution", quality),
            ("aspect_ratio", "16:9"),
            ("max_tokens", "24"),
            ("client_request_id", client_request_id),
            ("reference_images", FakeUpload()),
        ])

        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {"REDIS_URL": redis_url}))
            stack.enter_context(patch.object(queue_redis, "_REDIS_CLIENT", None))
            stack.enter_context(patch.object(web_workspace_api, "SEEDANCE25_QUEUE_NAME", queue_name))
            stack.enter_context(patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_GENERATION_ENABLED", True))
            stack.enter_context(patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_TARIFF_APPROVED", True))
            stack.enter_context(patch.object(web_workspace_api, "ensure_user_row"))
            stack.enter_context(patch.object(web_workspace_api, "get_balance", return_value=1000))
            if toapis:
                stack.enter_context(patch.dict(os.environ, {"SEEDANCE26_PRICE_TABLE": json.dumps({
                    "nabex_token_kopecks": 990,
                    "syntx_kopecks": {tier: {"5,0": 13200} for tier in ("720p", "1080p", "4k")},
                })}))
            else:
                stack.enter_context(patch.object(
                    web_workspace_api, "_workspace_video_charge_spec",
                    return_value={
                        "tokens": 12, "charge_reason": "seedance25_video", "refund_reason": "seedance25_video_refund",
                        "meta": {"origin": "workspace_video", "provider": "seedance25"},
                    },
                ))
            charge = stack.enter_context(patch.object(
                web_workspace_api, "charge_seedance25_once",
                return_value={"ok": True, "charged": True},
            ))
            legacy_debit = stack.enter_context(patch.object(web_workspace_api, "add_tokens"))
            stack.enter_context(patch.object(web_workspace_api, "get_workspace_generation_row", new=fake_get_generation))
            stack.enter_context(patch.object(web_workspace_api, "_insert_workspace_generation", new=fake_insert_generation))
            stack.enter_context(patch.object(web_workspace_api, "_upload_workspace_input_image", return_value=upload_url))
            stack.enter_context(patch.object(web_workspace_api, "enqueue_reliable_job", new=capture_enqueue))
            stack.enter_context(patch.object(web_workspace_api, "supabase", None))
            stack.enter_context(patch.object(
                web_workspace_api,
                "_update_workspace_generation",
                new=Mock(side_effect=lambda *a, **k: generation_updates.append((a, k))),
            ))
            finalize = stack.enter_context(patch.object(
                web_workspace_api, "_finalize_workspace_generation_from_url", new=AsyncMock()
            ))
            if toapis:
                stack.enter_context(patch.object(seedance_standard_toapis, "_client", side_effect=lambda _:
                    httpx.AsyncClient(transport=httpx.MockTransport(fake_toapis))))
            else:
                kie_submit = stack.enter_context(patch.object(
                    web_workspace_api, "run_seedance25_omni_reference_urls", new=AsyncMock(side_effect=fake_kie_submit)
                ))
            stack.enter_context(patch.object(workspace_worker_jobs, "_download_optional_bytes", new=AsyncMock(return_value=None)))
            stack.enter_context(patch.object(worker_redactor, "SEEDANCE25_QUEUE_NAME", queue_name))
            stack.enter_context(patch.object(redactor_pause, "dequeue_reliable_job", new=dequeue_one_then_stop))
            stack.enter_context(patch.object(worker_redactor, "set_reliable_job_state", new=capture_state_update))
            stack.enter_context(patch.object(worker_redactor, "ack_reliable_job", new=capture_ack))
            stack.enter_context(patch.object(worker_redactor, "_seedance25_load_task_id_from_ledger", new=Mock(return_value="")))
            try:
                response = await web_workspace_api.workspace_video_run(
                    request, {"telegram_user_id": 123}
                )

                self.assertTrue(response["ok"])
                self.assertEqual(response["status"], "queued")
                self.assertEqual(response["cost_tokens"], 12)
                charge.assert_called_once()
                self.assertEqual(charge.call_args.args[:2], (123, 12))
                self.assertTrue(charge.call_args.kwargs.get("ref_id"))
                legacy_debit.assert_not_called()
                self.assertEqual(len(enqueued_jobs), 1)
                self.assertEqual(enqueued_jobs[0]["provider"], "seedance25")
                self.assertEqual(enqueued_jobs[0]["kind"], "workspace_video_run")
                self.assertEqual(enqueued_jobs[0]["reference_image_urls"], [upload_url])
                self.assertEqual(enqueued_jobs[0]["charge_tokens"], 12)

                # A browser/network retry with the same client key must replay the
                # accepted generation, not debit again or enqueue another task.
                replay = await web_workspace_api.workspace_video_run(
                    FakeRequest(request.fields), {"telegram_user_id": 123}
                )
                self.assertTrue(replay["idempotent_replay"])
                self.assertEqual(replay["generation_id"], generation_id)
                self.assertEqual(replay["cost_tokens"], 0)
                charge.assert_called_once()
                self.assertEqual(len(enqueued_jobs), 1)

                # Run the real reliable Redis consumer loop. It is stopped only
                # after the first job is processed and ACKed.
                with self.assertRaises(asyncio.CancelledError):
                    await worker_redactor._seedance25_worker_slot(1, redactor_pause.RedactorPause())

                self.assertEqual(len(dequeued_jobs), 1)
                self.assertEqual(dequeued_jobs[0]["job_id"], enqueued_jobs[0]["job_id"])
                if toapis:
                    self.assertEqual(len(provider_posts), 1)
                    self.assertEqual(provider_posts[0]["model"], "seedance-2-6")
                    self.assertEqual(provider_posts[0]["resolution"], quality)
                    self.assertEqual(provider_posts[0]["image_with_roles"], [{"url": upload_url, "role": "reference_image"}])
                else:
                    kie_submit.assert_awaited_once()
                    kie_args = kie_submit.await_args.kwargs
                    self.assertEqual(kie_args["reference_image_urls"], [upload_url])
                    self.assertEqual(kie_args["reference_video_urls"], [])
                    self.assertEqual(kie_args["reference_audio_urls"], [])
                finalize.assert_awaited_once_with(
                    generation_id=generation_id,
                    user_id=123,
                    provider_video_url=result_url,
                )
                self.assertTrue(
                    any(update.get("task_id") == expected_task_id for update in state_updates),
                    "KIE taskId must be persisted to reliable Redis state before finalization.",
                )
                self.assertTrue(
                    any(update.get("terminal") == "completed" for update in state_updates),
                    "The worker must mark the reliable job terminal after success.",
                )
                self.assertEqual(ack_results, [True], "The real Redis Stream ACK must succeed.")
                redis_client = await queue_redis.get_redis(queue_name)
                stream_key = queue_redis._reliable_stream_key(queue_name)
                group_name = queue_redis._reliable_group_name(queue_name)
                pending = await redis_client.xpending(stream_key, group_name)
                self.assertEqual(int(pending.get("pending") or 0), 0, "ACK must clear the pending Redis entry.")
                self.assertEqual(await redis_client.xlen(stream_key), 0, "ACK must remove the completed stream entry.")
                self.assertTrue(
                    any(
                        len(args) > 1 and isinstance(args[1], dict)
                        and args[1].get("task_id") == expected_task_id
                        for args, _kwargs in generation_updates
                    ),
                    "KIE taskId must also be persisted to the Workspace generation record.",
                )
            finally:
                try:
                    client = await queue_redis.get_redis(queue_name)
                    keys = [queue_redis._reliable_stream_key(queue_name)]
                    for job in enqueued_jobs:
                        job_id = str(job.get("job_id") or "")
                        if job_id:
                            keys.append(queue_redis._reliable_dedupe_key(queue_name, job_id))
                            keys.append(queue_redis._reliable_state_key(queue_name, job_id))
                            keys.append(f"nabex:seedance-toapis:submission:{job_id}")
                    await client.delete(*keys)
                finally:
                    await queue_redis._reset_redis_client()


if __name__ == "__main__":
    unittest.main()
