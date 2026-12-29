import asyncio
import unittest

from happywan_transport import HappyWanFailed, HappyWanPending, poll_happywan, submit_happywan


class Journal:
    def __init__(self):
        self.data = {}
    async def begin(self, job_id, fingerprint, allow_create):
        old = self.data.get(job_id)
        if old:
            return ("existing", old[1]) if old[0] == fingerprint else ("conflict", "")
        if not allow_create:
            return "unknown", ""
        self.data[job_id] = (fingerprint, "")
        return "new", ""
    async def save_task_id(self, job_id, fingerprint, task_id):
        old = self.data.get(job_id)
        if not old or old[0] != fingerprint or (old[1] and old[1] != task_id):
            return False
        self.data[job_id] = (fingerprint, task_id)
        return True


class Response:
    def __init__(self, body):
        self.body = body
    def raise_for_status(self):
        return None
    def json(self):
        return self.body


class Client:
    def __init__(self):
        self.posts = 0
        self.lose_response = False
        self.state = {"taskId": "task-1", "state": "waiting"}
    async def post(self, url, **kwargs):
        self.posts += 1
        await asyncio.sleep(0)
        if self.lose_response:
            raise TimeoutError("simulated lost response")
        return Response({"code": 200, "data": {"taskId": "task-1"}})
    async def get(self, url, **kwargs):
        return Response({"code": 200, "data": self.state})


class HappyWanTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_accepted_toapis_job_recovers_after_routing_rollback(self):
        import os
        from unittest.mock import patch
        import httpx
        from happywan_config import new_happywan_backend
        from happywan_kie import build_happywan_request
        from happywan_transport import TOAPIS_URL, poll_toapis, toapis_request

        with patch.dict(os.environ, {"HAPPYWAN_STANDARD_BACKEND": "toapis"}):
            job = {"happywan_backend": new_happywan_backend()}
        payload = toapis_request(build_happywan_request(prompt="NABEX robot"), "job-1")
        calls = []
        task = "tsk_vid_123"
        def provider(request):
            calls.append(request.method)
            if request.method == "POST":
                self.assertEqual(str(request.url), TOAPIS_URL)
                return httpx.Response(200, json={"id": task})
            self.assertEqual(str(request.url), TOAPIS_URL + "/" + task)
            return httpx.Response(200, json={"id": task, "status": "completed",
                "result": {"data": [{"url": "https://files2.toapis.xyz/test.mp4"}]}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            args = dict(self.args, client=client, payload=payload)
            original = await submit_happywan(**args, initial_submission=True)
            with patch.dict(os.environ, {"HAPPYWAN_STANDARD_BACKEND": "kie"}):
                self.assertEqual(new_happywan_backend(), "kie")
                self.assertEqual(job["happywan_backend"], "toapis")
                restored = await submit_happywan(**args)
                self.assertEqual(restored, original)
                result = await poll_toapis(client=client, task_id=restored, token="test")
            self.assertEqual(result["result_urls"], ["https://files2.toapis.xyz/test.mp4"])
            self.assertEqual(calls, ["POST", "GET"])

    async def asyncSetUp(self):
        self.client = Client()
        self.journal = Journal()
        self.args = {
            "client": self.client, "journal": self.journal, "job_id": "job-1",
            "payload": {"model": "happywan/video", "input": {"prompt": "test"}},
            "token": "fake-test-token",
        }

    async def test_submit_then_recover_same_task(self):
        self.assertEqual(await submit_happywan(**self.args, initial_submission=True), "task-1")
        self.assertEqual(await submit_happywan(**self.args), "task-1")
        self.assertEqual(self.client.posts, 1)

    async def test_concurrent_submit_posts_once(self):
        results = await asyncio.gather(
            *[submit_happywan(**self.args, initial_submission=True) for _ in range(10)],
            return_exceptions=True,
        )
        self.assertEqual(self.client.posts, 1)
        self.assertIn("task-1", results)
        self.assertTrue(all(x == "task-1" or isinstance(x, HappyWanPending) for x in results))

    async def test_ambiguous_create_is_never_retried(self):
        self.client.lose_response = True
        for _ in range(2):
            with self.assertRaises(HappyWanPending):
                await submit_happywan(**self.args, initial_submission=True)
        self.assertEqual(self.client.posts, 1)

    async def test_recovery_without_journal_never_posts(self):
        with self.assertRaises(HappyWanPending):
            await submit_happywan(**self.args)
        self.assertEqual(self.client.posts, 0)

    async def test_conflicting_payload_never_posts_again(self):
        await submit_happywan(**self.args, initial_submission=True)
        self.args["payload"]["input"]["prompt"] = "changed"
        with self.assertRaises(HappyWanPending):
            await submit_happywan(**self.args, initial_submission=True)
        self.assertEqual(self.client.posts, 1)

    async def test_task_id_persistence_failure_never_recreates(self):
        class BrokenJournal(Journal):
            async def save_task_id(self, *args):
                return False
        self.journal = BrokenJournal()
        self.args["journal"] = self.journal
        for _ in range(2):
            with self.assertRaises(HappyWanPending):
                await submit_happywan(**self.args, initial_submission=True)
        self.assertEqual(self.client.posts, 1)

    async def test_poll_waiting_and_success(self):
        args = {"client": self.client, "task_id": "task-1", "token": "fake"}
        self.assertIsNone(await poll_happywan(**args))
        self.client.state.update(
            state="success",
            resultJson='{"resultUrls":["https://example.com/out.mp4"],"lastFrameUrl":"https://example.com/frame.jpg"}',
        )
        result = await poll_happywan(**args)
        self.assertEqual(result["result_urls"], ["https://example.com/out.mp4"])
        self.assertEqual(result["last_frame_url"], "https://example.com/frame.jpg")

    async def test_only_confirmed_fail_is_terminal(self):
        args = {"client": self.client, "task_id": "task-1", "token": "fake"}
        self.client.state.update(state="success", resultJson="{}")
        with self.assertRaises(HappyWanPending):
            await poll_happywan(**args)
        self.client.state.update(state="fail", taskId="wrong-task")
        with self.assertRaises(HappyWanPending):
            await poll_happywan(**args)
        self.client.state["taskId"] = "task-1"
        with self.assertRaises(HappyWanFailed):
            await poll_happywan(**args)


if __name__ == "__main__":
    unittest.main()
