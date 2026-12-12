import ast
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


def _source(path):
    return (ROOT / path).read_text(encoding="utf-8")


def _function(tree, name):
    return next(
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )


def _called_names(node):
    return {
        item.func.id for item in ast.walk(node)
        if isinstance(item, ast.Call) and isinstance(item.func, ast.Name)
    }


class Seedance25ReliableWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker_source = _source("worker_workspace_media.py")
        cls.jobs_source = _source("app/services/workspace_worker_jobs.py")
        cls.worker = ast.parse(cls.worker_source)
        cls.jobs = ast.parse(cls.jobs_source)

    def test_worker_starts_dedicated_seedance_queue_slots(self):
        main = _function(self.worker, "main")
        calls = _called_names(main)
        self.assertIn("_seedance25_worker_slot", calls)
        self.assertIn("dequeue_reliable_job", _called_names(_function(self.worker, "_seedance25_worker_slot")))

    def test_worker_uses_lease_ack_and_shutdown_requeue(self):
        slot = _function(self.worker, "_seedance25_worker_slot")
        calls = _called_names(slot)
        for required in ("ack_reliable_job", "requeue_reliable_job",
                         "set_reliable_job_state", "process_tg_seedance25_video_job"):
            self.assertIn(required, calls)
        heartbeat = _function(self.worker, "_seedance25_lease_heartbeat")
        self.assertIn("touch_reliable_job", _called_names(heartbeat))

    def test_task_id_is_persisted_to_redis_before_polling(self):
        persist = _function(self.worker, "_seedance25_persist_task_id_reliably")
        calls = _called_names(persist)
        persist_names = {
            item.id for item in ast.walk(persist) if isinstance(item, ast.Name)
        }
        self.assertNotIn("_seedance25_persist_task_id_to_ledger", persist_names)
        self.assertIn("set_reliable_job_state", calls)
        self.assertIn("get_reliable_job_state", calls)
        processor = _function(self.jobs, "process_tg_seedance25_video_job")
        self.assertIn("wait_seedance25_task", _called_names(processor))
        processor_names = {
            item.id for item in ast.walk(processor) if isinstance(item, ast.Name)
        }
        self.assertIn("_persist_task_id", processor_names)

    def test_provider_failure_refunds_but_unknown_submission_requires_review(self):
        processor = _function(self.jobs, "process_tg_seedance25_video_job")
        processor_names = {
            item.id for item in ast.walk(processor) if isinstance(item, ast.Name)
        }
        self.assertIn("refund_seedance25_once", processor_names)
        self.assertIn("Seedance25TaskFailedError", {
            item.id for item in ast.walk(processor) if isinstance(item, ast.Name)
        })
        self.assertIn("Seedance25SubmissionUnknownError", {
            item.id for item in ast.walk(processor) if isinstance(item, ast.Name)
        })
        slot_names = {
            item.id for item in ast.walk(_function(self.worker, "_seedance25_worker_slot"))
            if isinstance(item, ast.Name)
        }
        self.assertIn("Seedance25SubmissionUnknownError", slot_names)
        self.assertIn("review_required", self.worker_source)


if __name__ == "__main__":
    unittest.main()
