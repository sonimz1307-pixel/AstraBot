import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import HTTPException

import nano_banana_pro_new_kie as kie
from app.routers import web_workspace_api as ww
from app.services import workspace_worker_jobs as jobs


PNG_FIXTURE = b"\x89PNG\r\n\x1a\nmock-workspace-image"


class NanoBananaProNewKieMockTests(unittest.IsolatedAsyncioTestCase):
    async def test_kie_task_and_result_download_use_mock_transport_only(self):
        requests = []
        original_async_client = httpx.AsyncClient

        def handler(request):
            requests.append(request)
            if request.method == "POST" and request.url.path.endswith("/jobs/createTask"):
                return httpx.Response(200, json={"code": 200, "data": {"taskId": "fixture-task"}})
            if request.method == "GET" and request.url.path.endswith("/jobs/recordInfo"):
                self.assertEqual(request.url.params.get("taskId"), "fixture-task")
                return httpx.Response(200, json={
                    "code": 200,
                    "data": {
                        "state": "success",
                        "resultJson": json.dumps({"resultUrls": ["https://cdn.fixture.test/result.png"]}),
                    },
                })
            if request.method == "GET" and request.url.host == "cdn.fixture.test":
                return httpx.Response(200, content=PNG_FIXTURE)
            return httpx.Response(404, json={"code": 404, "msg": "unexpected mock request"})

        def mock_client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return original_async_client(*args, **kwargs)

        with (
            patch.object(kie, "KIE_API_BASE", "https://api.kie.ai"),
            patch.object(kie, "KIE_API_TOKEN", "offline-fixture-token"),
            patch.object(kie, "KIE_NBP_NEW_MAX_WAIT_SECONDS", 30),
            patch.object(kie.asyncio, "sleep", new=AsyncMock()),
            patch.object(kie.httpx, "AsyncClient", side_effect=mock_client),
        ):
            image, extension = await kie.handle_nano_banana_pro_new(
                "Fixture prompt",
                resolution="2K",
                output_format="png",
                aspect_ratio="1:1",
            )

        self.assertEqual(image, PNG_FIXTURE)
        self.assertEqual(extension, "png")
        self.assertEqual(len(requests), 3)
        create = requests[0]
        self.assertEqual(create.url.host, "api.kie.ai")
        self.assertEqual(create.headers["Authorization"], "Bearer offline-fixture-token")
        payload = json.loads(create.content)
        self.assertEqual(payload["model"], "nano-banana-pro")
        self.assertEqual(payload["input"]["prompt"], "Fixture prompt")
        self.assertEqual(payload["input"]["resolution"], "2K")
        self.assertEqual(payload["input"]["output_format"], "png")
        self.assertEqual(payload["input"]["aspect_ratio"], "1:1")
        self.assertEqual(requests[1].url.path, "/api/v1/jobs/recordInfo")
        self.assertEqual(requests[2].url.host, "cdn.fixture.test")

    async def test_confirmed_kie_task_failure_is_reported_without_result_download(self):
        requests = []
        original_async_client = httpx.AsyncClient

        def handler(request):
            requests.append(request)
            if request.method == "POST" and request.url.path.endswith("/jobs/createTask"):
                return httpx.Response(200, json={"code": 200, "data": {"taskId": "failed-fixture-task"}})
            if request.method == "GET" and request.url.path.endswith("/jobs/recordInfo"):
                return httpx.Response(200, json={
                    "code": 200,
                    "data": {"state": "fail", "failMsg": "fixture rejection", "failCode": "MOCK_FAIL"},
                })
            return httpx.Response(404)

        def mock_client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return original_async_client(*args, **kwargs)

        with (
            patch.object(kie, "KIE_API_BASE", "https://api.kie.ai"),
            patch.object(kie, "KIE_API_TOKEN", "offline-fixture-token"),
            patch.object(kie, "KIE_NBP_NEW_MAX_WAIT_SECONDS", 30),
            patch.object(kie.asyncio, "sleep", new=AsyncMock()),
            patch.object(kie.httpx, "AsyncClient", side_effect=mock_client),
        ):
            with self.assertRaisesRegex(kie.NanoBananaProNewError, "fixture rejection"):
                await kie.handle_nano_banana_pro_new("Fixture prompt")

        self.assertEqual(len(requests), 2)
        self.assertTrue(all(request.url.host == "api.kie.ai" for request in requests))


class WorkspaceImageMockPipelineTests(unittest.IsolatedAsyncioTestCase):
    def make_job(self, **overrides):
        job = {
            "job_id": "job-fixture",
            "generation_id": "generation-fixture",
            "user_id": 123,
            "provider": "nano_banana_pro_new",
            "model": "nano-banana-pro",
            "mode": "text_to_image",
            "prompt": "Fixture prompt",
            "run_prompt": "Fixture prompt",
            "resolution": "2K",
            "aspect_ratio": "1:1",
            "charge_tokens": 1,
            "charge_ref_id": "charge-fixture",
            "refund_reason": "nano_banana_pro_new_refund",
            "source_image_urls": [],
        }
        job.update(overrides)
        return job

    async def test_worker_persists_mocked_image_result_to_workspace_history(self):
        updates = []
        runner = AsyncMock(return_value=(PNG_FIXTURE, "png"))
        update = Mock(side_effect=lambda generation_id, values: updates.append((generation_id, dict(values))))
        storage_upload = Mock(return_value="https://storage.fixture.test/workspace_images/result.png")

        with (
            patch.object(jobs, "_download_optional_bytes", new=AsyncMock(return_value=None)),
            patch.object(ww, "_workspace_run_nano_banana_pro_new_site", new=runner),
            patch.object(ww, "_update_workspace_image_generation", new=update),
            patch.object(ww, "_workspace_image_output_path", return_value="workspace_images/fixture.png"),
            patch.object(ww, "upload_bytes_to_supabase", new=storage_upload),
            patch.object(ww, "_utc_now_iso", return_value="2026-12-09T00:00:00+00:00"),
            patch.object(ww, "add_tokens") as refund,
        ):
            await jobs.process_workspace_image_job(self.make_job())

        runner.assert_awaited_once()
        self.assertEqual(runner.await_args.kwargs["user_id"], 123)
        self.assertEqual(runner.await_args.kwargs["prompt"], "Fixture prompt")
        self.assertEqual(runner.await_args.kwargs["resolution"], "2K")
        self.assertEqual(runner.await_args.kwargs["aspect_ratio"], "1:1")
        storage_upload.assert_called_once_with(
            "workspace_images/fixture.png", PNG_FIXTURE, "image/png"
        )
        self.assertEqual(updates[-1][0], "generation-fixture")
        self.assertEqual(updates[-1][1]["status"], "completed")
        self.assertEqual(
            updates[-1][1]["image_url"],
            "https://storage.fixture.test/workspace_images/result.png",
        )
        self.assertEqual(updates[-1][1]["file_size_bytes"], len(PNG_FIXTURE))
        refund.assert_not_called()

    async def test_worker_refunds_synthetic_charge_after_confirmed_provider_error(self):
        updates = []
        refund = Mock()
        runner = AsyncMock(side_effect=kie.NanoBananaProNewError("mock provider rejection"))

        with (
            patch.object(jobs, "_download_optional_bytes", new=AsyncMock(return_value=None)),
            patch.object(ww, "_workspace_run_nano_banana_pro_new_site", new=runner),
            patch.object(ww, "_update_workspace_image_generation", side_effect=lambda gid, values: updates.append(dict(values))),
            patch.object(ww, "_mark_workspace_image_generation_failed") as mark_failed,
            patch.object(ww, "add_tokens", new=refund),
            patch.object(ww, "_utc_now_iso", return_value="2026-12-09T00:00:00+00:00"),
        ):
            await jobs.process_workspace_image_job(self.make_job())

        refund.assert_called_once()
        args, kwargs = refund.call_args
        self.assertEqual(args, (123, 1))
        self.assertEqual(kwargs["reason"], "nano_banana_pro_new_refund")
        self.assertEqual(kwargs["ref_id"], "charge-fixture")
        mark_failed.assert_called_once()
        self.assertEqual(mark_failed.call_args.args[0], "generation-fixture")

    def test_workspace_price_and_ledger_reason_are_defined_for_model(self):
        self.assertEqual(
            ww._workspace_image_cost("nano_banana_pro_new", "text_to_image", resolution="2K"),
            1,
        )
        self.assertEqual(
            ww._workspace_image_cost("nano_banana_pro_new", "text_to_image", resolution="4K"),
            2,
        )
        self.assertEqual(
            ww._workspace_image_charge_reason("nano_banana_pro_new", "text_to_image"),
            "nano_banana_pro_new",
        )


class _FakeForm(dict):
    def getlist(self, key):
        value = self.get(key)
        if value is None:
            return []
        return value if isinstance(value, list) else [value]


class _FakeRequest:
    def __init__(self, form):
        self._form = _FakeForm(form)

    async def form(self):
        return self._form


class WorkspaceImageRouteMockTests(unittest.IsolatedAsyncioTestCase):
    def make_request(self):
        return _FakeRequest({
            "provider": "nano_banana_pro_new",
            "model": "nano-banana-pro",
            "mode": "text_to_image",
            "prompt": "Fixture prompt",
            "resolution": "2K",
            "aspect_ratio": "1:1",
        })

    def route_patches(self, enqueue):
        return (
            patch.object(ww, "ensure_user_row"),
            patch.object(ww, "get_balance", return_value=100),
            patch.object(ww, "_workspace_has_nano_banana_basic_included", return_value=False),
            patch.object(ww, "_insert_workspace_image_generation", return_value="generation-fixture"),
            patch.object(ww, "add_tokens"),
            patch.object(ww, "enqueue_job", new=enqueue),
            patch.object(ww, "_mark_workspace_image_generation_failed"),
        )

    async def test_staging_generation_disabled_rejects_before_request_or_charge(self):
        with patch.dict(ww.os.environ, {"NABEX_STAGING_GENERATION_DISABLED": "1"}):
            with self.assertRaises(HTTPException) as caught:
                await ww.workspace_image_run(None, user={"telegram_user_id": 123})
        self.assertEqual(caught.exception.status_code, 503)
        self.assertIn("disabled", caught.exception.detail.lower())

    async def test_site_route_charges_synthetic_one_token_and_queues_workspace_job(self):
        enqueue = AsyncMock()
        patches = self.route_patches(enqueue)
        with patches[0], patches[1], patches[2], patches[3], patches[4] as charge, patches[5], patches[6]:
            result = await ww.workspace_image_run(
                self.make_request(), user={"telegram_user_id": 123}
            )

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "queued")
        self.assertEqual(result["tokens_required"], 1)
        charge.assert_called_once()
        self.assertEqual(charge.call_args.args[:2], (123, -1))
        self.assertEqual(charge.call_args.kwargs["reason"], "nano_banana_pro_new")
        enqueue.assert_awaited_once()
        job = enqueue.await_args.args[0]
        self.assertEqual(job["kind"], "workspace_image_run")
        self.assertEqual(job["provider"], "nano_banana_pro_new")
        self.assertEqual(job["charge_tokens"], 1)
        self.assertEqual(job["refund_reason"], "nano_banana_pro_new_refund")
        self.assertEqual(enqueue.await_args.kwargs["queue_name"], ww.WORKSPACE_IMAGE_QUEUE_NAME)

    async def test_site_route_refunds_synthetic_charge_when_queue_rejects_job(self):
        enqueue = AsyncMock(side_effect=RuntimeError("mock Redis enqueue failure"))
        patches = self.route_patches(enqueue)
        with patches[0], patches[1], patches[2], patches[3], patches[4] as charge, patches[5], patches[6] as mark_failed:
            with self.assertRaises(HTTPException) as caught:
                await ww.workspace_image_run(
                    self.make_request(), user={"telegram_user_id": 123}
                )

        self.assertEqual(caught.exception.status_code, 500)
        self.assertEqual(charge.call_count, 2)
        self.assertEqual(charge.call_args_list[0].args[:2], (123, -1))
        self.assertEqual(charge.call_args_list[1].args[:2], (123, 1))
        self.assertEqual(charge.call_args_list[1].kwargs["reason"], "nano_banana_pro_new_refund")
        mark_failed.assert_called_once_with(
            "generation-fixture", "mock Redis enqueue failure", error_code="queue_error"
        )


if __name__ == "__main__":
    unittest.main()
