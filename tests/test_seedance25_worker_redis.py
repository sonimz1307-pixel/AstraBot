import os
import unittest
from uuid import uuid4
from unittest.mock import patch

os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/15")

import worker_workspace_media as worker
from queue_redis import delete_reliable_job_state, get_reliable_job_state


class Seedance25RedisPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_task_id_is_written_and_read_back_from_reliable_state(self):
        queue_name = f"seedance25_test_{uuid4().hex}"
        job_id = f"job_{uuid4().hex}"
        task_id = f"kie_{uuid4().hex}"
        job = {"job_id": job_id, "charge_ref_id": str(uuid4())}
        try:
            with patch.object(worker, "SEEDANCE25_QUEUE_NAME", queue_name):
                await worker._seedance25_persist_task_id_reliably(job=job, task_id=task_id)
                state = await get_reliable_job_state(queue_name=queue_name, job_id=job_id)
            self.assertEqual(state.get("task_id"), task_id)
            self.assertEqual(state.get("phase"), "provider_running")
            self.assertEqual(job.get("resume_task_id"), task_id)
            self.assertEqual(job.get("provider_task_id"), task_id)
        finally:
            await delete_reliable_job_state(queue_name=queue_name, job_id=job_id)


if __name__ == "__main__":
    unittest.main()
