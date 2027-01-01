"""Offline contract for independent Seedance routes and recovery after rollback."""
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import seedance_standard_toapis as adapter
import seedance_25_kie as family
import seedance26


class FastAdapterTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.values = {}

        async def put(key, value, nx=False, **kwargs):
            if nx and key in self.values:
                return False
            self.values[key] = value
            return True

        async def transition(script, key_count, key, *args):
            # Only the submit and record operations are used by this fixture.
            current = self.values.get(key)
            if args and current in ("reserved", args[0]):
                self.values[key] = args[0]
                return 1
            if not args and current == "prepared":
                self.values[key] = "reserved"
                return 1
            return 0

        redis = SimpleNamespace(get=AsyncMock(side_effect=self.values.get), set=put, eval=transition)
        queue = SimpleNamespace(get_redis=AsyncMock(return_value=redis), _queue_key=str)
        self.enterContext(patch.dict(sys.modules, {"queue_redis": queue}))

    async def test_policy_rejection_is_terminal_and_hides_provider_details(self):
        task = "tsk_vid_fixture"
        result = {"id": task, "status": "failed", "error": {
            "code": "generation_failed", "reason": "content_policy_rejected",
            "raw_message": "private provider diagnostics"}}
        with patch.object(adapter, "_query", AsyncMock(return_value=result)) as query:
            with self.assertRaises(adapter.ToAPIsFailed) as failure:
                await adapter._wait(None, task)
            self.assertIn("проверкой безопасности", str(failure.exception))
            self.assertNotIn("private", str(failure.exception))
            query.assert_awaited_once_with(None, task)

    async def test_routes_are_independent(self):
        fast, standard = adapter.FAST_MODEL, adapter.STANDARD_MODEL
        for model in (fast, standard):
            self.assertEqual(await adapter.choose_backend("seedance_kie", model), "kie")
        await adapter._routing_backend("toapis", model=fast)
        self.assertEqual(await adapter.choose_backend("seedance_kie", standard), "kie")
        self.assertEqual(await adapter.choose_backend("seedance_kie", fast), "toapis")
        await adapter._routing_backend("toapis", model=standard)
        await adapter._routing_backend("kie", model=fast)
        self.assertEqual(await adapter.choose_backend("seedance_kie", standard), "toapis")
        self.assertEqual(await adapter.choose_backend("seedance_kie", fast), "kie")

    async def test_standard_1080p_rollback_is_independent(self):
        model = adapter.STANDARD_1080_MODEL
        for other in (adapter.STANDARD_MODEL, adapter.FAST_MODEL):
            await adapter._routing_backend("toapis", model=other)
        self.assertEqual(await adapter.choose_backend("seedance_kie", model), "kie")
        await adapter._routing_backend("toapis", model=model)
        self.assertEqual(await adapter.choose_backend("seedance_kie", model), "toapis")

        source = dict(prompt="NABEX robot", duration=4, resolution="1080p",
                      generate_audio=False, aspect_ratio="16:9")
        payload = adapter._payload(source, "test-standard-hd", model)
        self.assertEqual(payload, dict(source, model="seedance-2", client_business_id="test-standard-hd"))
        self.assertEqual(adapter.PROFILES[model].key_env, "TOAPIS_SEEDANCE_KEY")
        with self.assertRaises(adapter.ToAPIsFailed):
            adapter._payload(dict(source, resolution="720p"), "test-standard-hd", model)

        await adapter._routing_backend("kie", model=model)
        self.assertEqual(await adapter.choose_backend("seedance_kie", model), "kie")
        for other in (adapter.STANDARD_MODEL, adapter.FAST_MODEL):
            self.assertEqual(await adapter.choose_backend("seedance_kie", other), "toapis")

    async def test_seedance26_routes_all_qualities_to_toapis_and_reuses_accepted_task(self):
        for quality in ("720p", "1080p", "4k"):
            with self.subTest(quality=quality):
                model = f"seedance26-{quality}"
                self.assertEqual(await adapter.choose_backend("seedance26", model), "toapis")
                job_id = f"fixture-{quality}"
                state_key = f"nabex:seedance-toapis:submission:{job_id}"
                self.values[state_key] = "prepared"
                task = "tsk_vid_fixture26"
                media = "https://files.toapis.com/fixture.mp4"
                posts = []

                def provider(request):
                    self.assertEqual(request.headers["Authorization"], "Bearer seedance26-fixture")
                    if request.method == "POST":
                        posts.append(json.loads(request.content))
                        return httpx.Response(200, json={"id": task})
                    return httpx.Response(200, json={
                        "id": task, "status": "completed", "result": {"data": [{"url": media}]},
                    })

                source = dict(prompt="Test paper boat", duration=30, generate_audio=True,
                              resolution=quality, aspect_ratio="16:9")
                client = httpx.AsyncClient
                with (
                    patch.dict(os.environ, {"TOAPIS_SEEDANCE26_KEY": "seedance26-fixture"}),
                    patch.object(httpx, "AsyncClient", side_effect=lambda **kw: client(
                        transport=httpx.MockTransport(provider), **kw)),
                ):
                    for _ in range(2):
                        saved_task = AsyncMock()
                        self.assertEqual(await adapter.run(
                            source, job_id=job_id, on_task_id=saved_task, model=model,
                        ), media)
                        saved_task.assert_awaited_once_with(task)
                self.assertEqual(posts, [dict(source, model="seedance-2-6",
                                               client_business_id=f"nabex-seedance-2-6-{quality}-{job_id}")])

    def test_seedance26_validates_quality_duration_and_operation(self):
        source = dict(prompt="Test clip", duration=-1, resolution="4k", generate_audio=True,
                      aspect_ratio="adaptive", reference_video_urls=["https://media.example.test/source.mp4"])
        for operation in ("generate", "edit", "extend"):
            payload = adapter._payload(dict(source, video_operation=operation), "fixture", "seedance26-4k")
            self.assertEqual(payload.get("video_operation", "generate"), operation)
        for change in (
            {"duration": 3}, {"duration": 31}, {"resolution": "480p"},
            {"video_operation": "edit", "duration": 4},
            {"video_operation": "extend", "reference_video_urls": []},
        ):
            with self.subTest(change=change), self.assertRaises(adapter.ToAPIsFailed):
                adapter._payload(dict(source, **change), "fixture", "seedance26-4k")

    async def test_seedance26_preserves_model_through_worker_bridge(self):
        for quality in seedance26.RESOLUTIONS:
            model = f"seedance26-{quality}"
            call = dict(model=model, prompt="Test clip", duration=5)
            with patch.object(adapter, "run", AsyncMock(return_value="test.mp4")) as run:
                self.assertEqual(await family.run_seedance25_text_to_video(**call, toapis_job_id="fixture"), "test.mp4")
                self.assertEqual(run.await_args.kwargs["model"], model)
                self.assertEqual(run.await_args.args[0]["resolution"], quality)
                with self.assertRaises(family.Seedance25TaskFailedError):
                    await family.run_seedance25_text_to_video(**call)
                self.assertEqual(run.await_count, 1)

    def test_seedance26_quote_rounds_up_to_45_percent_margin_after_fees(self):
        fixture = json.dumps({
            "nabex_token_kopecks": 1000,
            "payment_fee_bps": 300,
            "toapis_cost_kopecks": {"720p": {"5,0": 6501}, "1080p": {"5,0": 9000}, "4k": {"5,0": 16000}},
        })
        with patch.dict(os.environ, {"SEEDANCE26_PRICE_TABLE": fixture}):
            self.assertTrue(seedance26.prices_available())
            for quality, expected in (("720p", 13), ("1080p", 18), ("4k", 31)):
                model = f"seedance26-{quality}"
                cost = family.seedance25_pricing_breakdown(model, 5)
                self.assertEqual(cost["tokens"], expected)
                minimum = cost["provider_cost_kopecks"] * 10000
                self.assertGreaterEqual(cost["retail_kopecks"] * 5200, minimum)
                self.assertLess((cost["retail_kopecks"] - 1000) * 5200, minimum)
                self.assertEqual(seedance26.token_table()[model]["5,0"], expected)
                with self.assertRaises(seedance26.PriceUnavailable):
                    family.seedance25_pricing_breakdown(model, 6)
        with patch.dict(os.environ, {"SEEDANCE26_PRICE_TABLE": ""}):
            self.assertFalse(seedance26.prices_available())
            self.assertEqual(seedance26.token_table(), {})

    async def test_fast_credentials_and_resume(self):
        source = dict(prompt="NABEX robot", duration=4, generate_audio=False,
                      resolution="480p", aspect_ratio="16:9")
        fast = adapter.FAST_MODEL
        # Durable state left by a worker stopped before it claimed the POST.
        self.values["nabex:seedance-toapis:submission:fixture"] = "prepared"
        task = "tsk_vid_fixture"
        url = "https://files.toapis.com/fixture.mp4"
        methods = []

        def provider(request):
            methods.append(request.method)
            self.assertEqual(request.headers["Authorization"], "Bearer fast-fixture")
            if request.method == "POST":
                payload = json.loads(request.content)
                self.assertEqual(payload, dict(source, model="seedance-2-fast",
                                               client_business_id="nabex-seedance-fast-fixture"))
                return httpx.Response(200, json={"id": task})
            self.assertTrue(request.url.path.endswith("/" + task))
            return httpx.Response(200, json={"id": task, "status": "completed",
                                             "result": {"data": [{"url": url}]}})

        client = httpx.AsyncClient
        self.enterContext(patch.object(httpx, "AsyncClient",
                          side_effect=lambda **kw: client(transport=httpx.MockTransport(provider), **kw)))
        self.enterContext(patch.dict(os.environ, {"TOAPIS_SEEDANCE_KEY": "standard-fixture",
                                                  "TOAPIS_SEEDANCE_FAST_KEY": ""}))
        with self.assertRaises(adapter.ToAPIsPending):
            adapter._client(fast)
        os.environ["TOAPIS_SEEDANCE_FAST_KEY"] = "fast-fixture"
        await adapter._routing_backend("toapis", model=fast)

        async def interrupt_after_acceptance(task_id):
            self.assertEqual(task_id, task)
            raise RuntimeError("worker stopped")

        with self.assertRaisesRegex(RuntimeError, "worker stopped"):
            await adapter.run(source, job_id="fixture", model=fast, on_task_id=interrupt_after_acceptance)
        await adapter._routing_backend("kie", model=fast)
        self.assertEqual(await adapter.run(source, job_id="fixture", model=fast, on_task_id=None), url)
        self.assertEqual(await adapter.resume(task, model=fast), url)
        self.assertEqual(methods, ["POST", "GET", "GET"])
        with self.assertRaises(adapter.ToAPIsFailed):
            adapter._payload(dict(source, resolution="720p"), "fixture", fast)
        self.assertEqual(adapter._payload(dict(source, resolution="720p"), "fixture")["model"], "seedance-2")

    async def test_seedance25_queue_route_edit_and_replay(self):
        model = "seedance25-480p"
        await adapter._routing_backend("toapis", model=model)
        self.assertEqual(await adapter.choose_backend("seedance25", model), "toapis")
        self.assertEqual(await adapter.choose_backend("seedance25", "seedance25-720p"), "kie")
        self.assertEqual(await adapter.choose_backend("seedance_kie", model), "kie")

        source = dict(prompt="NABEX robot", resolution="480p", duration=-1,
                      aspect_ratio="adaptive", generate_audio=True,
                      reference_video_urls=["https://example.invalid/robot.mp4"])
        task = "tsk_vid_robot25"
        output = "https://files.toapis.com/robot.mp4"
        calls = []

        def respond(request):
            calls.append(request.method)
            if request.method == "POST":
                payload = json.loads(request.content)
                self.assertEqual(payload["model"], "seedance-2-5")
                self.assertEqual(payload["video_operation"], "edit")
                self.assertEqual(payload["video_with_roles"], [
                    {"role": "reference_video", "url": source["reference_video_urls"][0]}
                ])
                return httpx.Response(200, json={"id": task})
            self.assertTrue(request.url.path.endswith(task))
            return httpx.Response(200, json={"id": task, "status": "completed",
                                             "result": {"data": [{"url": output}]}})

        client = httpx.AsyncClient
        with patch.object(httpx, "AsyncClient", side_effect=lambda **kw: client(
            transport=httpx.MockTransport(respond), **kw
        )), patch.dict(os.environ, {"TOAPIS_SEEDANCE25_KEY": "test"}):
            callback = AsyncMock()
            self.assertEqual(await adapter.run(source, job_id="edit25", model=model, on_task_id=callback), output)
            callback.assert_awaited_once_with(task)
            await adapter._routing_backend("kie", model=model)
            self.assertEqual(await adapter.choose_backend("seedance25", model), "kie")
            self.assertEqual(await adapter.run(source, job_id="edit25", model=model, on_task_id=None), output)
            self.assertEqual(calls, ["POST", "GET", "GET"])
