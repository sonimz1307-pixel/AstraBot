import inspect
import unittest
from unittest.mock import AsyncMock, patch

import gpt_image_26_queue as queue


class GPTImage26TelegramQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_telegram_job_is_accepted_by_the_existing_reliable_queue(self):
        job = {
            "job_id": "stable-telegram-image26-id",
            "generation_id": "stable-telegram-image26-id",
            "kind": "telegram_gpt_image_26_run",
            "provider": "gpt_image_26",
        }
        with patch.object(queue, "enqueue_reliable_job", new_callable=AsyncMock, return_value=job["job_id"]) as enqueue:
            result = await queue.enqueue_image26_job(job)

        self.assertEqual(result, job["job_id"])
        enqueue.assert_awaited_once_with(job, queue.IMAGE26_QUEUE, dedupe_ttl_sec=0)

    def test_existing_worker_does_not_discard_telegram_job_kind(self):
        source = inspect.getsource(queue.image26_worker)
        self.assertIn("telegram_gpt_image_26_run", source)


if __name__ == "__main__":
    unittest.main()
