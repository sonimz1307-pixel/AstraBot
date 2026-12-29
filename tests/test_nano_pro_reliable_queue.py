import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import nano_pro_queue as queue


class NanoProRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_route_off_by_default(self):
        job = {"type": "nano_banana_pro_new", "job_id": "original"}
        with patch.dict(os.environ, {"NANO_PRO_RELIABLE_ROUTE": ""}), patch.object(queue, "enqueue_job", new_callable=AsyncMock) as legacy:
            await queue.enqueue_nano_pro(job, "gen")
        legacy.assert_awaited_once_with(job, queue_name="gen")

    async def test_restart_after_receive_and_replay(self):
        job = {"type": "nano_banana_pro_new", "job_id": "telegram-job"}
        values = {}

        async def set_value(key, value, nx=False, **kwargs):
            if nx and key in values:
                return False
            values[key] = value
            return True

        async def handle(job, nano_pro_receipt):
            await nano_pro_receipt(261)

        gen = SimpleNamespace(handle_job=AsyncMock(side_effect=handle))
        redis = SimpleNamespace(get=AsyncMock(side_effect=values.get), set=set_value)
        with patch.dict(sys.modules, {"worker_gen": gen}):
            self.assertTrue(await queue.process(job, redis))
            self.assertTrue(await queue.process(job, redis))
            gen.handle_job.assert_awaited_once()
            values["nano-pro:delivery:telegram-job"] = "processing"
            self.assertFalse(await queue.process(job, redis))
            gen.handle_job.assert_awaited_once()

    async def test_finished_site_job_recovers_without_resubmit(self):
        jobs = SimpleNamespace(_image26_generation_row=Mock(return_value={"status": "completed", "image_url": "/ready.png"}),
                               process_workspace_image_job=AsyncMock())
        job = {"kind": "workspace_image_run", "provider": "nano_banana_pro_new", "user_id": 1,
               "generation_id": "image", "job_id": "image"}
        with patch.dict(sys.modules, {"app.services.workspace_worker_jobs": jobs}):
            self.assertTrue(await queue.process(job, None))
        jobs.process_workspace_image_job.assert_not_awaited()
