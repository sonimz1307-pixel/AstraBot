import ast
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKER_PATH = ROOT / "worker_workspace_image.py"


class GPTImage26ExistingWorkerIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = WORKER_PATH.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.main = next(
            node for node in cls.tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "main"
        )

    def test_existing_siteimage_worker_imports_reliable_image26_consumer(self):
        imports = [
            node for node in self.tree.body
            if isinstance(node, ast.ImportFrom) and node.module == "gpt_image_26_queue"
        ]
        imported = {alias.name for node in imports for alias in node.names}
        self.assertTrue({"image26_worker", "IMAGE26_QUEUE"}.issubset(imported))

    def test_existing_worker_registers_image26_consumer_with_safe_settlement(self):
        calls = [
            node for node in ast.walk(self.main)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "image26_worker"
        ]
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertTrue(call.args)
        self.assertIsInstance(call.args[0], ast.Name)
        self.assertEqual(call.args[0].id, "_process_image26_queue_job")
        kwargs = {item.arg: item.value for item in call.keywords}
        self.assertIn("settle_failure", kwargs)
        self.assertIsInstance(kwargs["settle_failure"], ast.Name)
        self.assertEqual(kwargs["settle_failure"].id, "_settle_image26_queue_failure")

        processor = next(
            node for node in self.tree.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_process_image26_queue_job"
        )
        processor_text = ast.get_source_segment(self.source, processor)
        self.assertIn("telegram_gpt_image_26_run", processor_text)
        self.assertIn("process_telegram_gpt_image_26_job", processor_text)
        self.assertIn("process_workspace_image_job", processor_text)

        settlement = next(
            node for node in self.tree.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_settle_image26_queue_failure"
        )
        settlement_text = ast.get_source_segment(self.source, settlement)
        self.assertIn("settle_telegram_image26_failure", settlement_text)
        self.assertIn("settle_image26_failure", settlement_text)

    def test_existing_worker_registers_nano_banana_3_with_telegram_and_workspace_dispatch(self):
        calls = [
            node for node in ast.walk(self.main)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "nb3_worker"
        ]
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertTrue(call.args)
        self.assertIsInstance(call.args[0], ast.Name)
        self.assertEqual(call.args[0].id, "_process_nb3_queue_job")
        kwargs = {item.arg: item.value for item in call.keywords}
        self.assertEqual(kwargs["settle_failure"].id, "_settle_nb3_queue_failure")

        processor = next(
            node for node in self.tree.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_process_nb3_queue_job"
        )
        processor_text = ast.get_source_segment(self.source, processor)
        self.assertIn("telegram_nano_banana_3_run", processor_text)
        self.assertIn("process_telegram_nano_banana_3_job", processor_text)
        self.assertIn("process_workspace_image_job", processor_text)

        settlement = next(
            node for node in self.tree.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_settle_nb3_queue_failure"
        )
        settlement_text = ast.get_source_segment(self.source, settlement)
        self.assertIn("settle_telegram_nb3_failure", settlement_text)
        self.assertIn("settle_nb3_failure", settlement_text)

    def test_reliable_image26_queue_is_checked_for_isolation(self):
        guards = [
            node for node in ast.walk(self.main)
            if isinstance(node, ast.If)
            and "GPT Image 2.6 reliable queue must be isolated" in ast.get_source_segment(self.source, node)
        ]
        self.assertEqual(len(guards), 1)
        guard_text = ast.get_source_segment(self.source, guards[0])
        self.assertIn("IMAGE26_QUEUE", guard_text)
        self.assertIn("WORKSPACE_IMAGE_QUEUE_NAME", guard_text)
        self.assertIn("WORKSPACE_GPT_IMAGE2_QUEUE_NAME", guard_text)


if __name__ == "__main__":
    unittest.main()
