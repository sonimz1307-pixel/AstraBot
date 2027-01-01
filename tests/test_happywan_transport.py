import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx

import happywan_kie
from happywan_transport import HappyWanFailed, HappyWanPending, poll_happywan, submit_happywan
from happywan_transport import TOAPIS_URL, poll_toapis, toapis_text_request


class Journal:
    def __init__(self):
        self.data = {}
        self.rejections = {}
    async def begin(self, job_id, fingerprint, allow_create):
        old = self.data.get(job_id)
        if old:
            if old[0] != fingerprint:
                return "conflict", ""
            if job_id in self.rejections:
                return "rejected", self.rejections[job_id]
            return "existing", old[1]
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

    async def get_rejection_code(self, job_id):
        return self.rejections.get(job_id, "")

    async def save_rejection(self, job_id, fingerprint, code):
        if self.data.get(job_id) != (fingerprint, "") or self.rejections.get(job_id, code) != code:
            return False
        self.rejections[job_id] = code
        return True


class Response:
    status_code = 200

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

    async def test_toapis_standard_persists_acceptance_and_rejections_without_reposting(self):
        payload = toapis_text_request(happywan_kie.build_happywan_request(prompt="fixture"), "job-1")
        self.assertEqual(payload["model"], "happywan")
        self.assertEqual(payload["client_business_id"], "job-1")
        task_id = "tsk_vid_fixture"
        media = "https://files2.toapis.xyz/test.mp4"
        for status in (200, 401, 402, None):
            with self.subTest(status=status):
                journal = Journal()
                posts = []

                def fake(request):
                    if request.method == "POST":
                        self.assertEqual(str(request.url), TOAPIS_URL)
                        posts.append(request)
                        if status is None:
                            raise httpx.ReadTimeout("fixture", request=request)
                        return httpx.Response(status, json={"id": task_id} if status == 200 else {})
                    self.assertEqual(str(request.url), f"{TOAPIS_URL}/{task_id}")
                    return httpx.Response(200, json={
                        "id": task_id, "status": "completed", "result": {"data": [{"url": media}]},
                    })

                async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as client:
                    args = dict(client=client, journal=journal, job_id="job-1", payload=payload, token="fixture")
                    for initial in (True, False):
                        if status == 200:
                            self.assertEqual(await submit_happywan(**args, initial_submission=initial), task_id)
                        else:
                            expected = HappyWanPending if status is None else HappyWanFailed
                            with self.assertRaises(expected):
                                await submit_happywan(**args, initial_submission=initial)
                    if status == 200:
                        self.assertEqual(await poll_toapis(client=client, task_id=task_id, token="fixture"),
                                         {"result_urls": [media]})
                self.assertEqual(len(posts), 1)

    async def test_http_and_application_rejections_reach_terminal_failure_after_restart(self):
        for status, body in ((401, {}), (402, {}), (200, {"code": 401}), (200, {"code": 402})):
            with self.subTest(status=status, body=body):
                journal = Journal()
                calls = []
                code = body.get("code", status)

                def fake_kie(request):
                    calls.append(request.method)
                    return httpx.Response(status, json=body)

                real_client = httpx.AsyncClient

                def client(**kwargs):
                    return real_client(**kwargs, transport=httpx.MockTransport(fake_kie))

                args = dict(user_id=42, job_id="job-rejected", charge_ref_id="charge-rejected", prompt="test")
                with (
                    patch.object(happywan_kie, "HAPPYWAN_GENERATION_ENABLED", True),
                    patch.object(happywan_kie, "KIE_API_TOKEN", "fixture"),
                    patch.object(happywan_kie, "RedisHappyWanJournal", return_value=journal),
                    patch("queue_redis.get_redis", new=AsyncMock()),
                    patch("happywan_billing.mark_happywan_submission_started", return_value=True),
                    patch.object(httpx, "AsyncClient", side_effect=client),
                ):
                    with self.assertRaisesRegex(happywan_kie.HappyWanTaskFailedError, str(code)):
                        await happywan_kie.run_happywan_video(**args, initial_submission=True)
                    with self.assertRaisesRegex(happywan_kie.HappyWanTaskFailedError, str(code)):
                        await happywan_kie.run_happywan_video(**args, initial_submission=False)
                self.assertEqual(calls, ["POST"])
                self.assertEqual(await journal.get_rejection_code(args["job_id"]), str(code))

    async def test_redirect_and_conflicting_reply_stay_ambiguous_without_second_post(self):
        for status, headers, body in (
            (307, {"Location": "https://example.test/redirect"}, {}),
            (200, {}, {"code": 402, "data": {"taskId": "possibly-accepted"}}),
            (402, {}, {"code": 200, "data": {"taskId": "possibly-accepted"}}),
        ):
            with self.subTest(status=status):
                calls = []

                def fake_kie(request):
                    calls.append(request.method)
                    return httpx.Response(status, headers=headers, json=body)

                async with httpx.AsyncClient(transport=httpx.MockTransport(fake_kie), follow_redirects=True) as client:
                    args = {**self.args, "client": client, "journal": Journal()}
                    for _ in range(2):
                        with self.assertRaises(HappyWanPending):
                            await submit_happywan(**args, initial_submission=True)
                self.assertEqual(calls, ["POST"])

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
