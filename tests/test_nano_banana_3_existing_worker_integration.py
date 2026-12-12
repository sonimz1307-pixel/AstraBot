import ast
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKER_PATH = ROOT / "worker_workspace_image.py"


class NanoBanana3ExistingWorkerIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = WORKER_PATH.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.main = next(
            node for node in cls.tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "main"
        )

    def test_existing_siteimage_worker_imports_reliable_nb3_consumer_and_gate(self):
        imports = [
            node for node in self.tree.body
            if isinstance(node, ast.ImportFrom) and node.module == "nano_banana_3_queue"
        ]
        imported = {alias.name for node in imports for alias in node.names}
        self.assertTrue({"nb3_worker", "NB3_QUEUE"}.issubset(imported))
        gates = [
            node for node in self.tree.body
            if isinstance(node, ast.ImportFrom) and node.module == "nano_banana_3_feature_flags"
        ]
        gated = {alias.name for node in gates for alias in node.names}
        self.assertIn("worker_enabled", gated)

    def test_existing_worker_registers_nb3_consumer_with_safe_settlement(self):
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
        self.assertIn("settle_failure", kwargs)
        self.assertIsInstance(kwargs["settle_failure"], ast.Name)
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
        self.assertIn("enabled", kwargs)
        self.assertIsInstance(kwargs["enabled"], ast.Call)
        self.assertIsInstance(kwargs["enabled"].func, ast.Name)
        self.assertEqual(kwargs["enabled"].func.id, "nb3_worker_enabled")


    def test_worker_verifies_selected_nb3_model_and_resolution(self):
        path = ROOT / "app" / "services" / "workspace_worker_jobs.py"
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        processor = next(
            node for node in tree.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "process_workspace_image_job"
        )
        calls = [
            node for node in ast.walk(processor)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "NB3Charge"
        ]
        self.assertEqual(len(calls), 1)
        charge = calls[0]
        self.assertEqual(len(charge.args), 6)
        model_source = ast.get_source_segment(source, charge.args[4])
        resolution_source = ast.get_source_segment(source, charge.args[5])
        self.assertIn("nb3_model", model_source)
        self.assertIn("nb3_resolution", resolution_source)

    def test_reliable_nb3_queue_is_checked_for_isolation(self):
        guards = [
            node for node in ast.walk(self.main)
            if isinstance(node, ast.If)
            and "Nano Banana 3 reliable queue must be isolated" in ast.get_source_segment(self.source, node)
        ]
        self.assertEqual(len(guards), 1)
        guard_text = ast.get_source_segment(self.source, guards[0])
        self.assertIn("NB3_QUEUE", guard_text)
        self.assertIn("WORKSPACE_IMAGE_QUEUE_NAME", guard_text)
        self.assertIn("WORKSPACE_GPT_IMAGE2_QUEUE_NAME", guard_text)


if __name__ == "__main__":
    unittest.main()
