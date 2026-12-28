"""Offline contract for independent Seedance routes and recovery after rollback."""
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import seedance_standard_toapis as adapter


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
