import ast
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


def _tree(path):
    return ast.parse((ROOT / path).read_text(encoding="utf-8"))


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


class PartnerEventsReliableWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)

    def test_partner_events_use_a_dedicated_reliable_consumer(self):
        main = _function(self.tree, "main")
        self.assertIn("_partner_events_worker_slot(0)", ast.get_source_segment(self.source, main))
        queues_assignment = next(
            node for node in main.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "queues" for target in node.targets)
        )
        queue_list = queues_assignment.value.args[0]
        self.assertIsInstance(queue_list, ast.List)
        queue_names = {
            item.id for item in queue_list.elts if isinstance(item, ast.Name)
        }
        self.assertNotIn("PARTNER_EVENTS_QUEUE_NAME", queue_names)

    def test_reliable_consumer_uses_stream_ack_recovery_and_dead_letter(self):
        slot = _function(self.tree, "_partner_events_worker_slot")
        calls = _called_names(slot)
        for required in (
            "dequeue_reliable_job",
            "ack_reliable_job",
            "requeue_reliable_job",
            "enqueue_reliable_job",
            "get_reliable_job_state",
            "set_reliable_job_state",
            "_handle",
        ):
            self.assertIn(required, calls)
        self.assertIn("PARTNER_EVENTS_MAX_ATTEMPTS", self.source)
        self.assertIn("PARTNER_EVENTS_DEAD_LETTER_QUEUE_NAME", self.source)
        self.assertIn('"terminal": "dead_lettered"', self.source)

    def test_worker_renews_lease_while_processing(self):
        heartbeat = _function(self.tree, "_partner_events_lease_heartbeat")
        self.assertIn("touch_reliable_job", _called_names(heartbeat))
        self.assertIn("PARTNER_EVENTS_RELIABLE_TOUCH_SEC", self.source)

    def test_terminal_state_is_checked_before_processing_and_acknowledged(self):
        slot = _function(self.tree, "_partner_events_worker_slot")
        source = ast.get_source_segment(self.source, slot)
        self.assertLess(source.index("get_reliable_job_state"), source.index("asyncio.create_task(_handle(job))"))
        completed_state = source.index('"terminal": "completed"')
        self.assertGreater(source.index("acked = await ack_reliable_job", completed_state), completed_state)

    def test_legacy_queue_tasks_have_exceptions_observed(self):
        loop = _function(self.tree, "_queue_loop")
        self.assertIn("task.add_done_callback(_observe_queue_task)", ast.get_source_segment(self.source, loop))
        observer = _function(self.tree, "_observe_queue_task")
        self.assertIn("task.result", ast.get_source_segment(self.source, observer))


if __name__ == "__main__":
    unittest.main()
