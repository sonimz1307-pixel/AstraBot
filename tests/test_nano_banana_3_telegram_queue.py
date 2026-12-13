import inspect
import unittest
from unittest.mock import AsyncMock, patch

import nano_banana_3_queue as queue


class NanoBanana3TelegramQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_telegram_job_is_accepted_by_the_existing_reliable_queue(self):
        job = {
            "job_id": "stable-telegram-nb3-id",
            "generation_id": "stable-telegram-nb3-id",
            "kind": "telegram_nano_banana_3_run",
            "provider": "nano_banana_3",
        }
        with patch.object(queue, "enqueue_reliable_job", new_callable=AsyncMock, return_value=job["job_id"]) as enqueue:
            result = await queue.enqueue_nb3_job(job)

        self.assertEqual(result, job["job_id"])
        enqueue.assert_awaited_once_with(job, queue.NB3_QUEUE, dedupe_ttl_sec=0)

    def test_existing_worker_does_not_discard_telegram_job_kind(self):
        source = inspect.getsource(queue.nb3_worker)
        self.assertIn("telegram_nano_banana_3_run", source)


if __name__ == "__main__":
    unittest.main()
