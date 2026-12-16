import ast
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


class PartnerEventsEntrypointTests(unittest.TestCase):
    def test_entrypoint_starts_only_the_partner_events_consumer(self):
        path = ROOT / "worker_partner_events.py"
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))

        imports_worker_chat = any(
            isinstance(node, ast.ImportFrom)
            and node.module == "worker_chat"
            and any(alias.name == "_partner_events_worker_slot" for alias in node.names)
            for node in ast.walk(tree)
        )
        self.assertTrue(imports_worker_chat)

        main = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "main"
        )
        calls = [
            node for node in ast.walk(main)
            if isinstance(node, ast.Await)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
        ]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].value.func.id, "_partner_events_worker_slot")
        self.assertEqual(len(calls[0].value.args), 1)
        self.assertEqual(calls[0].value.args[0].value, 0)
