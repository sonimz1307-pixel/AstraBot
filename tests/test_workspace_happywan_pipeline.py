"""HappyWan end-to-end application pipeline tests with real ephemeral Redis and fake KIE HTTP.

These tests exercise the real Workspace API queue handoff, the real reliable
worker consumer, the real HappyWan KIE transport/journal, and the Telegram
worker processor. They never call the external KIE API or generate paid media.
"""
import asyncio
import os
import unittest
from uuid import NAMESPACE_URL, uuid4, uuid5
from unittest.mock import AsyncMock, patch

import httpx

import happywan_billing
import happywan_config
import happywan_kie
import happywan_worker
import queue_redis
from happywan_transport import RedisHappyWanJournal
from app.routers import web_workspace_api as workspace_api
from app.services import workspace_worker_jobs


_WORKSPACE_PRODUCTION_ENV = {
    "HAPPYWAN_PRODUCTION_MODE": "true",
    "HAPPYWAN_PRODUCTION_CONFIRMATION": "I_CONFIRM_HAPPYWAN_PRODUCTION_ONLY",
    "REDIS_URL": "rediss://workspace-release-redis.example.test:6379/0",
    "HAPPYWAN_PRODUCTION_REDIS_HOST": "workspace-release-redis.example.test",
    "SUPABASE_URL": "https://workspace-release-db.example.test",
    "HAPPYWAN_PRODUCTION_SUPABASE_HOST": "workspace-release-db.example.test",
}


class _FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class _FakeKieAsyncClient:
    """Drop-in async HTTP client: createTask + recordInfo, no network access."""

    instances = []
    task_id = "happywan-ci-task-1"
    result_url = "https://cdn.example.test/happywan-ci-video.mp4"

    def __init__(self, *args, **kwargs):
        self.posts = []
        self.gets = []
        type(self).instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return _FakeResponse({"code": 200, "data": {"taskId": self.task_id}})

    async def get(self, url, **kwargs):
        self.gets.append((url, kwargs))
        return _FakeResponse({
            "code": 200,
            "data": {
                "taskId": self.task_id,
                "state": "success",
                "resultJson": {"resultUrls": [self.result_url]},
            },
        })


class _Form(dict):
    def getlist(self, key):
        return []


class _Request:
    def __init__(self, values):
        self.values = _Form(values)

    async def form(self):
        return self.values


class WorkspaceArchiveRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_download_failure_defers_existing_video_for_archiving(self):
        video_url = "https://cdn.example.test/completed.mp4"
        with (
            patch.object(workspace_api, "_update_workspace_generation"),
            patch.object(workspace_api, "_archive_workspace_video_via_downloader",
                         new=AsyncMock(return_value=None)),
            patch.object(workspace_api, "_download_video_to_tempfile",
                         new=AsyncMock(side_effect=TimeoutError("download timed out"))),
            patch.object(workspace_api, "_defer_workspace_video_archive", new=AsyncMock()) as defer,
        ):
            await workspace_api._finalize_workspace_generation_from_url(
                generation_id="generation-test", user_id=42, provider_video_url=video_url,
            )
        defer.assert_awaited_once_with("generation-test", 42, video_url, "archive_error")


class HappyWanWorkspaceReleaseTests(unittest.IsolatedAsyncioTestCase):
    def test_pending_happywan_history_localizes_older_worker_status(self):
        row = dict(provider="happywan", status="processing", error_code="provider_pending",
                   error_message="createTask outcome unknown")
        pending = workspace_api._serialize_workspace_generation(row, include_access_urls=False)
        self.assertIn("Заявка требует проверки", pending["error_message"])
        accepted = workspace_api._serialize_workspace_generation(dict(row, task_id="known"), include_access_urls=False)
        self.assertIn("проверяет статус видео", accepted["error_message"])
        other_provider = workspace_api._serialize_workspace_generation(dict(row, provider="kling"), include_access_urls=False)
        self.assertEqual(other_provider["error_message"], row["error_message"])

    async def test_invalid_workspace_request_id_is_rejected_before_storage_or_billing(self):
        request = _Request({
            "provider": "happywan", "model": "happywan/video", "mode": "text_to_video",
            "prompt": "Invalid request ID fixture", "max_tokens": "10", "client_request_id": "invalid-request-id",
        })
        with (
            patch.object(workspace_api, "_workspace_happywan_launch_blocker", return_value=None),
            patch.object(workspace_api, "get_workspace_generation_row") as get_generation,
            patch.object(workspace_api, "ensure_user_row") as ensure_user,
            patch.object(workspace_api, "charge_happywan_once") as charge,
            patch.object(workspace_api, "enqueue_reliable_job", new_callable=AsyncMock) as enqueue,
        ):
            with self.assertRaises(workspace_api.HTTPException) as raised:
                await workspace_api.workspace_video_run(request, {"telegram_user_id": 42})
        self.assertEqual(raised.exception.status_code, 400)
        get_generation.assert_not_called()
        ensure_user.assert_not_called()
        charge.assert_not_called()
        enqueue.assert_not_awaited()

    def test_workspace_browser_fallback_id_has_a_stable_billing_uuid(self):
        legacy = "workspace-video-1767150000000-abc123"
        other = "workspace-video-1767150000000-abc124"
        expected = str(uuid5(NAMESPACE_URL, f"nabex:workspace:happywan:client-request:{legacy}"))
        self.assertEqual(workspace_api._workspace_happywan_billing_request_id(legacy), expected)
        self.assertEqual(workspace_api._workspace_happywan_billing_request_id(expected), expected)
        self.assertNotEqual(workspace_api._workspace_happywan_billing_request_id(other), expected)

    async def test_workspace_can_replay_a_historical_noncanonical_generation_id(self):
        spelling = str(uuid4()).upper()
        generation_id = str(uuid5(NAMESPACE_URL, f"nabex:workspace:happywan:generation:42:{spelling}"))
        request = _Request({
            "provider": "happywan", "model": "happywan/video", "mode": "text_to_video",
            "prompt": "Original request", "max_tokens": "10", "client_request_id": spelling,
        })
        row = dict(id=generation_id, status="queued", prompt="Original request", duration_sec=5,
                   resolution="720P", aspect_ratio="adaptive", enable_audio=True)
        with (
            patch.object(workspace_api, "_workspace_happywan_launch_blocker", return_value=None),
            patch.object(workspace_api, "get_workspace_generation_row",
                         side_effect=lambda _, item_id: row if item_id == generation_id else None),
            patch.object(workspace_api, "get_balance", return_value=100),
            patch.object(workspace_api, "charge_happywan_once") as charge,
            patch.object(workspace_api, "enqueue_reliable_job", new_callable=AsyncMock) as enqueue,
        ):
            replay = await workspace_api.workspace_video_run(request, {"telegram_user_id": 42})
        self.assertEqual(replay["generation_id"], generation_id)
        self.assertEqual(replay["cost_tokens"], 0)
        charge.assert_not_called()
        enqueue.assert_not_awaited()

    async def test_workspace_replays_legacy_uuid_aliases_despite_a_billing_conflict_row(self):
        canonical = "abcdef12-1234-4567-abcd-1234567890ab"
        original = canonical.upper()
        original_id = str(uuid5(NAMESPACE_URL, f"nabex:workspace:happywan:generation:42:{original}"))
        canonical_id = str(uuid5(NAMESPACE_URL, f"nabex:workspace:happywan:generation:42:{canonical}"))
        original_job = str(uuid5(NAMESPACE_URL, f"nabex:workspace:happywan:job:42:{original}"))
        row = dict(id=original_id, status="completed", prompt="Original request", duration_sec=5,
                   resolution="720P", aspect_ratio="adaptive", enable_audio=True)
        rows = {original_id: row, canonical_id: dict(row, id=canonical_id, error_code="billing_conflict")}
        settings = dict(provider="happywan", model="happywan/video", mode="text_to_video",
                        prompt="Original request", max_tokens="10")
        with (
            patch.object(workspace_api, "_workspace_happywan_launch_blocker", return_value=None),
            patch.object(workspace_api, "get_workspace_generation_row", side_effect=lambda _, key: rows.get(key)),
            patch.object(workspace_api, "get_happywan_workspace_charge_meta",
                         return_value={"happywan_job_id": original_job}),
            patch.object(workspace_api, "get_balance", return_value=100),
            patch.object(workspace_api, "_insert_workspace_generation") as insert,
            patch.object(workspace_api, "charge_happywan_once") as charge,
            patch.object(workspace_api, "enqueue_reliable_job", new_callable=AsyncMock) as enqueue,
        ):
            for spelling in (canonical, original, "AbCdEf12-1234-4567-AbCd-1234567890aB"):
                replay = await workspace_api.workspace_video_run(
                    _Request(dict(settings, client_request_id=spelling)), {"telegram_user_id": 42},
                )
                self.assertEqual(replay["generation_id"], original_id)
                self.assertEqual(replay["cost_tokens"], 0)
            with self.assertRaises(workspace_api.HTTPException) as changed:
                await workspace_api.workspace_video_run(
                    _Request(dict(settings, client_request_id=canonical, prompt="Different prompt")),
                    {"telegram_user_id": 42},
                )
            self.assertEqual(changed.exception.status_code, 409)
        insert.assert_not_called()
        charge.assert_not_called()
        enqueue.assert_not_awaited()

    async def test_legacy_45_second_replay_uses_original_ledger_duration(self):
        request_id = str(uuid4())
        generation_id = str(uuid5(NAMESPACE_URL, f"nabex:workspace:happywan:generation:42:{request_id}"))
        settings = {
            "provider": "happywan", "model": "happywan/video", "mode": "text_to_video",
            "prompt": "Test scene", "resolution": "720P", "max_tokens": "90", "client_request_id": request_id,
        }
        row = dict(id=generation_id, status="queued", duration_sec=45, prompt=settings["prompt"],
                   resolution="720P", aspect_ratio="adaptive", enable_audio=True)
        user = {"telegram_user_id": 42}
        with (
            patch.object(workspace_api, "_workspace_happywan_launch_blocker", return_value=None),
            patch.object(workspace_api, "get_workspace_generation_row", return_value=row),
            patch.object(workspace_api, "get_balance", return_value=0),
            patch.object(workspace_api, "get_happywan_workspace_charge_duration") as charge_duration,
            patch.object(workspace_api, "charge_happywan_once") as charge,
            patch.object(workspace_api, "enqueue_reliable_job", new_callable=AsyncMock) as enqueue,
        ):
            for original, changed in ((-1, 45), (45, -1)):
                charge_duration.return_value = original
                replay = await workspace_api.workspace_video_run(_Request(dict(settings, duration=original)), user)
                self.assertEqual(replay["generation_id"], generation_id)
                self.assertEqual(replay["cost_tokens"], 0)
                with self.assertRaises(workspace_api.HTTPException) as raised:
                    await workspace_api.workspace_video_run(_Request(dict(settings, duration=changed)), user)
                self.assertEqual(raised.exception.status_code, 409)
            charge_duration.assert_called_with(42, request_id)
            charge_duration.return_value = None
            with self.assertRaises(workspace_api.HTTPException) as raised:
                await workspace_api.workspace_video_run(_Request(dict(settings, duration=45)), user)
            self.assertEqual(raised.exception.status_code, 503)
            charge.assert_not_called()
            enqueue.assert_not_awaited()

    async def test_production_workspace_requires_its_own_opt_in_before_charging(self):
        request = _Request({
            "provider": "happywan", "model": "happywan/video", "mode": "text_to_video",
            "prompt": "Release policy fixture", "max_tokens": "10",
        })
        with (
            patch.dict(os.environ, _WORKSPACE_PRODUCTION_ENV, clear=True),
            patch.object(workspace_api, "HAPPYWAN_GENERATION_ENABLED", True),
            patch.object(workspace_api, "HAPPYWAN_WORKSPACE_PRODUCTION_ENABLED", False),
            patch.object(workspace_api, "charge_happywan_once") as charge,
            patch.object(workspace_api, "enqueue_reliable_job") as enqueue,
        ):
            self.assertTrue(happywan_config.happywan_queue_redis_url_allowed())
            self.assertFalse(workspace_api._workspace_happywan_text_to_video_enabled())
            with self.assertRaises(workspace_api.HTTPException) as raised:
                await workspace_api.workspace_video_run(request, {"telegram_user_id": 6262})
        self.assertEqual(raised.exception.status_code, 503)
        charge.assert_not_called()
        enqueue.assert_not_called()

    def test_production_workspace_opt_in_respects_environment_and_queue_guards(self):
        with (
            patch.dict(os.environ, _WORKSPACE_PRODUCTION_ENV, clear=True),
            patch.object(workspace_api, "HAPPYWAN_GENERATION_ENABLED", True),
            patch.object(workspace_api, "HAPPYWAN_WORKSPACE_PRODUCTION_ENABLED", True),
            patch.object(workspace_api, "happywan_queue_conflicts", return_value=[]),
        ):
            self.assertTrue(workspace_api._workspace_happywan_text_to_video_enabled())
            with patch.object(workspace_api, "happywan_queue_conflicts", return_value=["WAN3_QUEUE_NAME"]):
                self.assertFalse(workspace_api._workspace_happywan_text_to_video_enabled())
            with patch.dict(os.environ, {"REDIS_URL": "redis://127.0.0.1:6379/15"}):
                self.assertFalse(workspace_api._workspace_happywan_text_to_video_enabled())


class HappyWanPipelineTests(unittest.IsolatedAsyncioTestCase):
    def test_workspace_edit_quote_uses_source_duration_for_output_reservation(self):
        quote = workspace_api._workspace_video_charge_spec(
            provider="happywan",
            model="happywan/video",
            mode="video_edit",
            duration=-1,
            resolution="720P",
            enable_audio=True,
            quality="standard",
            happywan_video_reference_duration_sec=10.5,
        )
        self.assertEqual(quote["tokens"], 42)
        self.assertEqual(quote["meta"]["input_video_seconds"], 10.5)
        self.assertEqual(quote["meta"]["output_reserved_seconds"], 10.5)
        self.assertEqual(quote["meta"]["billable_seconds"], 21.0)

    async def asyncSetUp(self):
        if not os.getenv("REDIS_URL"):
            self.skipTest("REDIS_URL must point to the isolated GitHub Actions Redis service")
        self._staging_env_patch = patch.dict(
            os.environ,
            {
                "HAPPYWAN_STAGING_MODE": "true",
                "HAPPYWAN_STAGING_CONFIRMATION": "I_CONFIRM_HAPPYWAN_STAGING_ONLY",
                "HAPPYWAN_REDIS_URL": "",
                "SUPABASE_URL": "https://stage.example.net",
                "HAPPYWAN_STAGING_SUPABASE_HOST": "stage.example.net",
                "SUPABASE_SERVICE_KEY": "test-stage-key",
                "KIE_API_TOKEN": "test-kie-token",
            },
        )
        self._staging_env_patch.start()
        self.addCleanup(self._staging_env_patch.stop)
        await queue_redis._reset_redis_client()
        self.redis = await queue_redis.get_redis()
        await self.redis.ping()
        self.created_queues = []
        self.created_jobs = []
        _FakeKieAsyncClient.instances.clear()

    async def asyncTearDown(self):
        try:
            for queue_name, job_id in self.created_jobs:
                journal = RedisHappyWanJournal(self.redis)
                await self.redis.delete(
                    queue_redis._reliable_stream_key(queue_name),
                    queue_redis._reliable_dedupe_key(queue_name, job_id),
                    queue_redis._reliable_state_key(queue_name, job_id),
                    queue_redis._reliable_state_key(queue_redis.TELEGRAM_VIDEO_REPEAT_STATE, job_id),
                    journal._key(job_id),
                )
        finally:
            await queue_redis._reset_redis_client()

    def _new_queue(self):
        name = "happywan-pipeline-ci-" + uuid4().hex
        self.created_queues.append(name)
        return name

    async def _run_worker_until_terminal(self, queue_name, job_id):
        worker_task = asyncio.create_task(happywan_worker._happywan_worker_slot(1))
        try:
            state = {}
            for _ in range(300):
                state = await queue_redis.get_reliable_job_state(
                    queue_name=queue_name, job_id=job_id
                )
                stream_length = await self.redis.xlen(
                    queue_redis._reliable_stream_key(queue_name)
                )
                if state.get("terminal") in {"failed", "manual_review"}:
                    break
                if state.get("terminal") == "completed" and stream_length == 0:
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(state.get("terminal"), "completed", state)
            self.assertEqual(
                await self.redis.xlen(queue_redis._reliable_stream_key(queue_name)),
                0,
            )
            return state
        finally:
            worker_task.cancel()
            await asyncio.gather(worker_task, return_exceptions=True)

    def _worker_patches(self, stack, queue_name):
        stack.enter_context(patch.object(happywan_worker, "HAPPYWAN_QUEUE_NAME", queue_name))
        stack.enter_context(patch.object(happywan_kie, "HAPPYWAN_QUEUE_NAME", queue_name))
        stack.enter_context(patch.object(happywan_worker, "load_happywan_task_id", return_value=""))
        stack.enter_context(patch.object(happywan_worker, "is_happywan_provider_submission_started", return_value=False))
        stack.enter_context(patch.object(happywan_worker, "persist_happywan_task_id", return_value=True))
        stack.enter_context(patch.object(
            happywan_worker, "wan3_release_enqueue_marker", new=AsyncMock(return_value=True)
        ))
        stack.enter_context(patch.object(happywan_billing, "mark_happywan_submission_started", return_value=True))
        stack.enter_context(patch.object(happywan_kie, "HAPPYWAN_GENERATION_ENABLED", True))
        stack.enter_context(patch.object(happywan_kie, "KIE_API_TOKEN", "ci-fake-kie-token"))
        stack.enter_context(patch.object(httpx, "AsyncClient", _FakeKieAsyncClient))

    async def test_workspace_api_to_real_redis_worker_and_fake_kie(self):
        await self._verify_workspace_pipeline(production=False)

    async def test_workspace_production_release_uses_real_redis_and_fake_kie(self):
        await self._verify_workspace_pipeline(production=True)

    async def test_workspace_retries_distinguish_automatic_and_fixed_45_second_duration(self):
        for duration in (-1, 45):
            with self.subTest(duration=duration):
                await self._verify_workspace_pipeline(production=True, duration=duration)

    async def _verify_workspace_pipeline(self, *, production: bool, duration: int = 5):
        user_id = 4242
        reserved_seconds = 45 if duration == -1 else duration
        tokens = 2 * reserved_seconds
        client_request_id = str(uuid4())
        generation_id = str(uuid5(
            NAMESPACE_URL,
            f"nabex:workspace:happywan:generation:{user_id}:{client_request_id}",
        ))
        job_id = str(uuid5(
            NAMESPACE_URL,
            f"nabex:workspace:happywan:job:{user_id}:{client_request_id}",
        ))
        charge_ref_id = str(uuid4())
        queue_name = self._new_queue()
        self.created_jobs.append((queue_name, job_id))
        charge = {
            "user_id": user_id,
            "amount": tokens,
            "ref_id": charge_ref_id,
            "fingerprint": "a" * 64,
            "model": "happywan/video",
            "resolution": "720P",
            "origin": "workspace_video",
        }
        stored_generations = {}
        request = _Request({
            "provider": "happywan",
            "model": "happywan/video",
            "mode": "text_to_video",
            "prompt": "CI-only mock provider pipeline",
            "duration": str(duration),
            "resolution": "720P",
            "aspect_ratio": "16:9",
            "enable_audio": "true",
            "client_request_id": client_request_id,
            "max_tokens": str(tokens),
        })

        from contextlib import ExitStack
        with ExitStack() as stack:
            stack.enter_context(patch.object(workspace_api, "HAPPYWAN_GENERATION_ENABLED", True))
            stack.enter_context(patch.object(workspace_api, "HAPPYWAN_QUEUE_NAME", queue_name))
            stack.enter_context(patch.object(workspace_api, "happywan_queue_conflicts", return_value=[]))
            if production:
                # Test the API against a production-shaped policy while the worker still uses CI Redis.
                stack.enter_context(patch.object(workspace_api, "HAPPYWAN_WORKSPACE_PRODUCTION_ENABLED", True))
                stack.enter_context(patch.object(
                    workspace_api, "happywan_queue_redis_url_allowed",
                    side_effect=lambda: happywan_config.happywan_queue_redis_url_allowed(_WORKSPACE_PRODUCTION_ENV),
                ))
                stack.enter_context(patch.object(workspace_api, "happywan_staging_queue_redis_url_allowed", return_value=False))
            stack.enter_context(patch.object(workspace_api, "ensure_user_row", return_value=None))
            stack.enter_context(patch.object(workspace_api, "get_balance", return_value=100))
            stack.enter_context(patch.object(
                workspace_api,
                "get_workspace_generation_row",
                side_effect=lambda _uid, row_id: stored_generations.get(str(row_id)),
            ))
            stack.enter_context(patch.object(
                workspace_api,
                "_insert_workspace_generation",
                side_effect=lambda row: stored_generations.setdefault(str(row["id"]), dict(row))["id"],
            ))
            charge_mock = stack.enter_context(patch.object(
                workspace_api, "charge_happywan_once", return_value=charge_ref_id
            ))
            stack.enter_context(patch.object(
                workspace_api, "prepare_happywan_charge", return_value=charge
            ))
            # Keep the application database completely out of this CI test.
            stack.enter_context(patch.object(workspace_api, "supabase", None))
            stack.enter_context(patch.object(workspace_api, "get_happywan_workspace_charge_meta", return_value=None))
            stack.enter_context(patch.object(
                workspace_worker_jobs.ww, "_update_workspace_generation", return_value=None
            ))
            archive = stack.enter_context(patch.object(
                workspace_worker_jobs.ww, "_finalize_workspace_generation_from_url",
                new=AsyncMock(return_value=None),
            ))
            self._worker_patches(stack, queue_name)

            self.assertTrue(workspace_api._workspace_happywan_text_to_video_enabled())
            if production:
                for restrictions, status_code in (
                    ({"mode": "image_to_video"}, 409),
                    ({"mode": "omni_reference"}, 409),
                    ({"mode": "video_edit"}, 409),
                    ({"mode": "video_extend"}, 409),
                    ({"max_tokens": ""}, 422),
                    ({"max_tokens": "9"}, 422),
                ):
                    with self.subTest(restrictions=restrictions), self.assertRaises(workspace_api.HTTPException) as raised:
                        await workspace_api.workspace_video_run(
                            _Request({**request.values, **restrictions}), {"telegram_user_id": user_id}
                        )
                    self.assertEqual(raised.exception.status_code, status_code)
                charge_mock.assert_not_called()
                self.assertEqual(stored_generations, {})
                self.assertFalse(await queue_redis.reliable_job_was_enqueued(queue_name=queue_name, job_id=job_id))

            result = await workspace_api.workspace_video_run(
                request, {"telegram_user_id": user_id}
            )
            self.assertTrue(result["ok"])
            self.assertEqual(result["generation_id"], generation_id)
            self.assertEqual(result["cost_tokens"], tokens)
            self.assertEqual(stored_generations[generation_id]["duration_sec"], reserved_seconds)
            self.assertEqual(stored_generations[generation_id]["happywan_requested_duration_sec"], duration)
            self.assertTrue(await queue_redis.reliable_job_was_enqueued(
                queue_name=queue_name, job_id=job_id
            ))

            # Repeating the same client request must return the original
            # generation without a second debit or a second queue entry.
            replay = await workspace_api.workspace_video_run(
                request, {"telegram_user_id": user_id}
            )
            self.assertTrue(replay.get("idempotent_replay"))
            self.assertEqual(replay["generation_id"], generation_id)
            self.assertEqual(replay["cost_tokens"], 0)

            other_duration = {-1: "45", 45: "-1"}.get(duration, "2")
            for field, value in (
                ("prompt", "A different scene"), ("duration", other_duration), ("resolution", "1080P"),
                ("aspect_ratio", "adaptive"), ("enable_audio", "false"),
            ):
                with self.subTest(field=field):
                    with self.assertRaises(workspace_api.HTTPException) as raised:
                        await workspace_api.workspace_video_run(
                            _Request({**request.values, field: value}), {"telegram_user_id": user_id},
                        )
                    self.assertEqual(raised.exception.status_code, 409)

            # Simulate another request inserting the row after our first lookup.
            for retry_duration in (str(duration), other_duration):
                with (
                    patch.object(workspace_api, "get_workspace_generation_row",
                                 side_effect=[None, stored_generations[generation_id]]),
                    patch.object(workspace_api, "_insert_workspace_generation",
                                 side_effect=RuntimeError("Duplicate generation ID")),
                ):
                    competing = _Request({**request.values, "duration": retry_duration})
                    if retry_duration == str(duration):
                        replay = await workspace_api.workspace_video_run(competing, {"telegram_user_id": user_id})
                        self.assertEqual(replay["generation_id"], generation_id)
                        self.assertEqual(replay["cost_tokens"], 0)
                    else:
                        with self.assertRaises(workspace_api.HTTPException) as raised:
                            await workspace_api.workspace_video_run(competing, {"telegram_user_id": user_id})
                        self.assertEqual(raised.exception.status_code, 409)
            charge_mock.assert_called_once()
            self.assertEqual(len(stored_generations), 1)
            self.assertEqual(await self.redis.xlen(queue_redis._reliable_stream_key(queue_name)), 1)

            state = await self._run_worker_until_terminal(queue_name, job_id)
            self.assertEqual(state.get("task_id"), _FakeKieAsyncClient.task_id)
            archive.assert_awaited_once_with(
                generation_id=generation_id, user_id=user_id,
                provider_video_url=_FakeKieAsyncClient.result_url,
            )
            journal_task_id = await RedisHappyWanJournal(self.redis).get_task_id(job_id)
            self.assertEqual(journal_task_id, _FakeKieAsyncClient.task_id)

        client = _FakeKieAsyncClient.instances[-1]
        self.assertEqual(len(client.posts), 1)
        self.assertEqual(len(client.gets), 1)
        self.assertEqual(
            client.posts[0][0],
            "https://api.kie.ai/api/v1/jobs/createTask",
        )
        self.assertEqual(client.posts[0][1]["json"]["model"], "happywan/video")
        self.assertEqual(client.posts[0][1]["json"]["input"]["resolution"], "720P")
        self.assertEqual(client.posts[0][1]["json"]["input"]["duration"], duration)

    async def test_workspace_worker_resumes_persisted_task_id_without_new_submission(self):
        existing_task_id = "happywan-already-created-task"
        job = {
            "job_id": "workspace-resume-" + uuid4().hex,
            "generation_id": str(uuid4()),
            "user_id": 7373,
            "provider": "happywan",
            "model": "happywan/video",
            "mode": "text_to_video",
            "prompt": "resume existing provider task",
            "duration": 5,
            "resolution": "720P",
            "aspect_ratio": "16:9",
            "enable_audio": True,
            "initial_submission": False,
            "resume_task_id": existing_task_id,
            "charge_ref_id": str(uuid4()),
            "charge_tokens": 10,
            "happywan_charge": {"ref_id": str(uuid4()), "amount": 10},
            "refund_reason": "happywan_video_refund",
            "tier": "standard",
        }
        run_provider = AsyncMock(return_value=_FakeKieAsyncClient.result_url)
        from contextlib import ExitStack
        with ExitStack() as stack:
            stack.enter_context(patch.object(workspace_api, "supabase", None))
            stack.enter_context(patch.object(
                workspace_api, "_update_workspace_generation", return_value=None
            ))
            stack.enter_context(patch.object(
                workspace_api, "_finalize_workspace_generation_from_url",
                new=AsyncMock(return_value=None),
            ))
            stack.enter_context(patch.object(
                happywan_kie, "run_happywan_video", new=run_provider
            ))
            result = await workspace_worker_jobs.process_workspace_video_job(
                job, on_provider_task_id=AsyncMock()
            )

        self.assertTrue(result)
        run_provider.assert_awaited_once()
        self.assertEqual(
            run_provider.await_args.kwargs["resume_task_id"],
            existing_task_id,
        )
        self.assertFalse(run_provider.await_args.kwargs["initial_submission"])

    async def test_telegram_reliable_worker_to_fake_kie_and_video_delivery(self):
        user_id = 5252
        chat_id = 5252
        job_id = uuid4().hex
        charge_ref_id = str(uuid4())
        queue_name = self._new_queue()
        self.created_jobs.append((queue_name, job_id))
        snapshot = {"job_id": job_id}
        job = {
            "job_id": job_id,
            "kind": "tg_happywan_video_run",
            "recovery_snapshot": snapshot,
            "provider": "happywan",
            "chat_id": chat_id,
            "user_id": user_id,
            "prompt": "CI-only Telegram mock provider pipeline",
            "mode": "text_to_video",
            "duration": 5,
            "resolution": "720P",
            "aspect_ratio": "16:9",
            "enable_audio": True,
            "charge_tokens": 10,
            "charge_ref_id": charge_ref_id,
            "happywan_charge": {
                "user_id": user_id,
                "amount": 10,
                "ref_id": charge_ref_id,
                "fingerprint": "b" * 64,
                "model": "happywan/video",
                "resolution": "720P",
                "origin": "telegram_video",
            },
            "initial_submission": True,
            "tier": "standard",
        }
        await queue_redis.enqueue_reliable_job(
            job, queue_name=queue_name, dedupe_ttl_sec=0
        )

        from contextlib import ExitStack
        with ExitStack() as stack:
            send_video = stack.enter_context(patch.object(
                workspace_worker_jobs, "_tg_send_video_url", new=AsyncMock(return_value=None)
            ))
            self._worker_patches(stack, queue_name)
            state = await self._run_worker_until_terminal(queue_name, job_id)
            send_video.assert_awaited_once_with(
                chat_id, _FakeKieAsyncClient.result_url, caption="✅ HappyWan готов",
                reply_markup={"inline_keyboard": [
                    [{"text": "🔁 Повторить", "callback_data": f"video_again:run:{job_id}"}],
                    [{"text": "✏️ Изменить и повторить", "callback_data": f"video_again:edit:{job_id}"}],
                ]},
            )
            stored = await queue_redis.get_reliable_job_state(
                queue_name=queue_redis.TELEGRAM_VIDEO_REPEAT_STATE, job_id=job_id,
            )
            self.assertEqual(stored.get("repeat_owner"), [chat_id, user_id])
            self.assertEqual(stored.get("recovery_snapshot"), snapshot)
            self.assertEqual(state.get("task_id"), _FakeKieAsyncClient.task_id)
            self.assertEqual(
                await RedisHappyWanJournal(self.redis).get_task_id(job_id),
                _FakeKieAsyncClient.task_id,
            )

        client = _FakeKieAsyncClient.instances[-1]
        self.assertEqual(len(client.posts), 1)
        self.assertEqual(len(client.gets), 1)
        self.assertEqual(client.posts[0][1]["json"]["model"], "happywan/video")
        self.assertEqual(client.posts[0][1]["json"]["input"]["resolution"], "720P")
        self.assertEqual(client.posts[0][1]["json"]["input"]["duration"], 5)

    async def test_workspace_edit_with_image_and_audio_references_reach_fake_kie(self):
        user_id = 6464
        generation_id = str(uuid4())
        job_id = "workspace-happywan-edit-" + uuid4().hex
        charge_ref_id = str(uuid4())
        queue_name = self._new_queue()
        self.created_jobs.append((queue_name, job_id))
        image_url = "https://cdn.example.test/workspace-edit-image.jpg"
        source_video_url = "https://cdn.example.test/workspace-edit-source.mp4"
        audio_url = "https://cdn.example.test/workspace-edit-audio.mp3"
        upload_urls = {
            "workspace-source-video": source_video_url,
            "workspace-audio-reference": audio_url,
        }
        job = {
            "job_id": job_id,
            "kind": "workspace_video_run",
            "generation_id": generation_id,
            "user_id": user_id,
            "provider": "happywan",
            "model": "happywan/video",
            "mode": "video_edit",
            "prompt": "Edit the source video using the supplied visual and audio references",
            "duration": -1,
            "resolution": "720P",
            "aspect_ratio": "adaptive",
            "enable_audio": True,
            "charge_tokens": 102,
            "charge_ref_id": charge_ref_id,
            "happywan_charge": {
                "user_id": user_id,
                "amount": 102,
                "ref_id": charge_ref_id,
                "fingerprint": "d" * 64,
                "model": "happywan/video",
                "resolution": "720P",
                "origin": "workspace_video",
            },
            "initial_submission": True,
            "tier": "standard",
            "reference_image_urls": [image_url],
            "reference_video_upload_ids": ["workspace-source-video"],
            "reference_audio_upload_ids": ["workspace-audio-reference"],
            "reference_video_durations_sec": [6.0],
            "reference_audio_durations_sec": [4.0],
        }
        await queue_redis.enqueue_reliable_job(
            job, queue_name=queue_name, dedupe_ttl_sec=0
        )

        from contextlib import ExitStack
        with ExitStack() as stack:
            stack.enter_context(patch.object(
                workspace_worker_jobs, "_workspace_upload_url",
                side_effect=lambda _uid, upload_id: upload_urls[upload_id],
            ))
            stack.enter_context(patch.object(workspace_worker_jobs.ww, "supabase", None))
            stack.enter_context(patch.object(
                workspace_worker_jobs.ww, "_update_workspace_generation", return_value=None
            ))
            stack.enter_context(patch.object(
                workspace_worker_jobs.ww, "_finalize_workspace_generation_from_url",
                new=AsyncMock(return_value=None),
            ))
            self._worker_patches(stack, queue_name)
            state = await self._run_worker_until_terminal(queue_name, job_id)

        self.assertEqual(state.get("task_id"), _FakeKieAsyncClient.task_id)
        client = _FakeKieAsyncClient.instances[-1]
        self.assertEqual(len(client.posts), 1)
        payload = client.posts[0][1]["json"]
        self.assertEqual(payload["input"]["reference_task_type"], "edit")
        self.assertEqual(payload["input"]["duration"], -1)
        self.assertEqual(payload["input"]["reference_image_urls"], [image_url])
        self.assertEqual(payload["input"]["reference_video_urls"], [source_video_url])
        self.assertEqual(payload["input"]["reference_audio_urls"], [audio_url])

    async def test_telegram_edit_with_image_and_audio_references_reach_fake_kie(self):
        user_id = 5353
        chat_id = 5353
        job_id = "tg-happywan-edit-" + uuid4().hex
        charge_ref_id = str(uuid4())
        queue_name = self._new_queue()
        self.created_jobs.append((queue_name, job_id))
        job = {
            "job_id": job_id,
            "kind": "tg_happywan_video_run",
            "provider": "happywan",
            "chat_id": chat_id,
            "user_id": user_id,
            "prompt": "Edit the source video using the supplied visual and audio references",
            "mode": "video_edit",
            "duration": -1,
            "resolution": "720P",
            "aspect_ratio": "adaptive",
            "enable_audio": True,
            "charge_tokens": 100,
            "charge_ref_id": charge_ref_id,
            "happywan_charge": {
                "user_id": user_id,
                "amount": 100,
                "ref_id": charge_ref_id,
                "fingerprint": "c" * 64,
                "model": "happywan/video",
                "resolution": "720P",
                "origin": "telegram_video",
            },
            "initial_submission": True,
            "tier": "standard",
            "image_file_ids": ["telegram-image-1"],
            "video_file_ids": ["telegram-source-video-1"],
            "audio_file_ids": ["telegram-audio-1"],
        }
        await queue_redis.enqueue_reliable_job(
            job, queue_name=queue_name, dedupe_ttl_sec=0
        )

        downloads = {
            "telegram-image-1": (b"image-reference-bytes", "reference.jpg"),
            "telegram-source-video-1": (b"source-video-bytes", "source.mp4"),
            "telegram-audio-1": (b"audio-reference-bytes", "reference.mp3"),
        }

        async def fake_download(file_id, *, timeout=600.0):
            return downloads[file_id]

        durations = {
            b"source-video-bytes": 6.0,
            b"audio-reference-bytes": 4.0,
        }

        def fake_duration(raw, suffix=".mp4"):
            return durations[raw]

        def fake_upload(_user_id, media_type, index, _raw, filename=None):
            return f"https://cdn.example.test/{media_type}-{index}"

        from contextlib import ExitStack
        with ExitStack() as stack:
            send_video = stack.enter_context(patch.object(
                workspace_worker_jobs, "_tg_send_video_url", new=AsyncMock(return_value=None)
            ))
            stack.enter_context(patch.object(
                workspace_worker_jobs, "_tg_download_file_id",
                new=AsyncMock(side_effect=fake_download),
            ))
            stack.enter_context(patch("video_duration.get_duration_seconds_from_bytes", side_effect=fake_duration))
            stack.enter_context(patch.object(
                happywan_kie, "upload_happywan_reference_bytes", side_effect=fake_upload
            ))
            self._worker_patches(stack, queue_name)
            state = await self._run_worker_until_terminal(queue_name, job_id)

        send_video.assert_awaited_once_with(
            chat_id, _FakeKieAsyncClient.result_url, caption="✅ HappyWan готов"
        )
        self.assertEqual(state.get("task_id"), _FakeKieAsyncClient.task_id)
        client = _FakeKieAsyncClient.instances[-1]
        self.assertEqual(len(client.posts), 1)
        payload = client.posts[0][1]["json"]
        self.assertEqual(payload["input"]["reference_task_type"], "edit")
        self.assertEqual(payload["input"]["duration"], -1)
        self.assertEqual(payload["input"]["reference_image_urls"], [
            "https://cdn.example.test/image-1"
        ])
        self.assertEqual(payload["input"]["reference_video_urls"], [
            "https://cdn.example.test/video-1"
        ])
        self.assertEqual(payload["input"]["reference_audio_urls"], [
            "https://cdn.example.test/audio-1"
        ])

    async def test_workspace_generation_gate_rejects_before_billing_or_queue(self):
        request = _Request({
            "provider": "happywan",
            "model": "happywan/video",
            "mode": "text_to_video",
            "prompt": "must stay blocked",
            "duration": "5",
            "resolution": "720P",
            "client_request_id": str(uuid4()),
        })
        from contextlib import ExitStack
        with ExitStack() as stack:
            stack.enter_context(patch.object(workspace_api, "HAPPYWAN_GENERATION_ENABLED", False))
            charge = stack.enter_context(patch.object(workspace_api, "charge_happywan_once"))
            enqueue = stack.enter_context(patch.object(workspace_api, "enqueue_reliable_job"))
            with self.assertRaises(workspace_api.HTTPException) as raised:
                await workspace_api.workspace_video_run(
                    request, {"telegram_user_id": 6262}
                )
        self.assertEqual(raised.exception.status_code, 503)
        charge.assert_not_called()
        enqueue.assert_not_called()


if __name__ == "__main__":
    unittest.main()
