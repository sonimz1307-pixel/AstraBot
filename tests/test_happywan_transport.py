import asyncio
import unittest
from happywan_transport import HappyWanFailed, HappyWanPending, submit_happywan, poll_happywan


class Journal:
    def __init__(self):
        self.data = {}
        self.reject_save = False

    async def begin(self, job_id, fingerprint, allow_create):
        if job_id in self.data:
            old, task = self.data[job_id]
            return ("existing", task) if old == fingerprint else ("conflict", "")
        if not allow_create:
            return "unknown", ""
        self.data[job_id] = (fingerprint, "")
        return "new", ""

    async def save_task_id(self, job_id, fingerprint, task_id):
        if self.reject_save:
            return False
        self.data[job_id] = (fingerprint, task_id)
        return True


class Response:
    def __init__(self, body):
        self.body = body
    def raise_for_status(self):
        pass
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
            raise TimeoutError()
        return Response({"code": 200, "data": {"taskId": "task-1"}})
    async def get(self, url, **kwargs):
        return Response({"code": 200, "data": self.state})


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = Client()
        self.journal = Journal()
        self.args = dict(client=self.client, journal=self.journal, job_id="job-1",
                         payload={"model": "happywan/video", "input": {"prompt": "test"}},
                         token="fake-test-token")

    async def test_submit_then_recover(self):
        self.assertEqual(await submit_happywan(**self.args, initial_submission=True), "task-1")
        self.assertEqual(await submit_happywan(**self.args), "task-1")
        self.assertEqual(self.client.posts, 1)

    async def test_concurrent_submission(self):
        result = await asyncio.gather(*[submit_happywan(**self.args, initial_submission=True) for _ in range(10)], return_exceptions=True)
        self.assertEqual(self.client.posts, 1)
        self.assertIn("task-1", result)
        self.assertTrue(all(x == "task-1" or isinstance(x, HappyWanPending) for x in result))

    async def test_ambiguous_create_not_repeated(self):
        self.client.lose_response = True
        for _ in range(2):
            with self.assertRaises(HappyWanPending):
                await submit_happywan(**self.args, initial_submission=True)
        self.assertEqual(self.client.posts, 1)

    async def test_recovery_missing_journal_never_posts(self):
        with self.assertRaises(HappyWanPending):
            await submit_happywan(**self.args)
        self.assertEqual(self.client.posts, 0)

    async def test_conflicting_payload_never_posts_again(self):
        await submit_happywan(**self.args, initial_submission=True)
        self.args["payload"]["input"]["prompt"] = "different"
        with self.assertRaises(HappyWanPending):
            await submit_happywan(**self.args, initial_submission=True)
        self.assertEqual(self.client.posts, 1)

    async def test_failed_task_id_persistence_no_recreate(self):
        self.journal.reject_save = True
        for _ in range(2):
            with self.assertRaises(HappyWanPending):
                await submit_happywan(**self.args, initial_submission=True)
        self.assertEqual(self.client.posts, 1)

    async def test_poll_waiting_and_success(self):
        args = dict(client=self.client, task_id="task-1", token="fake")
        self.assertIsNone(await poll_happywan(**args))
        self.client.state.update(state="success", resultJson='{"resultUrls":["https://example.com/out.mp4"],"lastFrameUrl":"https://example.com/frame.jpg"}')
        self.assertEqual((await poll_happywan(**args))["last_frame_url"], "https://example.com/frame.jpg")

    async def test_only_confirmed_failure_is_terminal(self):
        args = dict(client=self.client, task_id="task-1", token="fake")
        self.client.state.update(state="success", resultJson="{}")
        with self.assertRaises(HappyWanPending):
            await poll_happywan(**args)
        self.client.state.update(state="fail", taskId="different")
        with self.assertRaises(HappyWanPending):
            await poll_happywan(**args)
        self.client.state["taskId"] = "task-1"
        with self.assertRaises(HappyWanFailed):
            await poll_happywan(**args)
