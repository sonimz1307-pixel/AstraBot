"""Regression tests for authenticated Kling 3 KIE workspace routes.

These structural tests protect the security boundary without contacting Supabase,
KIE, or performing uploads/generations.
"""
import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "app/routers/kling3_kie.py"


class Kling3KieAuthBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = SOURCE.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.functions = {
            node.name: node for node in cls.tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

    def test_create_requires_authenticated_workspace_user(self):
        node = self.functions["kling3_kie_create"]
        args = {arg.arg: arg for arg in node.args.args}
        self.assertIn("user", args)
        user_default = node.args.defaults[-1]
        self.assertIsInstance(user_default, ast.Call)
        self.assertEqual(ast.unparse(user_default.func), "Depends")
        self.assertEqual(ast.unparse(user_default.args[0]), "get_current_workspace_user")
        self.assertNotIn("telegram_user_id", [arg.arg for arg in node.args.args])

    def test_create_bills_authenticated_user_not_request_payload(self):
        node = self.functions["kling3_kie_create"]
        source = ast.get_source_segment(self.source, node)
        self.assertIn('user.get("workspace_user_id")', source)
        self.assertIn('user.get("telegram_user_id")', source)
        self.assertIn("add_tokens(\n            billing_user_id", source)
        self.assertNotIn("body.telegram_user_id", source)

    def test_upload_requires_authenticated_workspace_user(self):
        node = self.functions["kling3_kie_upload_reference"]
        args = {arg.arg: arg for arg in node.args.args}
        self.assertIn("user", args)
        self.assertNotIn("telegram_user_id", args)
        user_default = node.args.defaults[-1]
        self.assertIsInstance(user_default, ast.Call)
        self.assertEqual(ast.unparse(user_default.func), "Depends")
        self.assertEqual(ast.unparse(user_default.args[0]), "get_current_workspace_user")

    def test_upload_storage_path_uses_authenticated_user(self):
        node = self.functions["kling3_kie_upload_reference"]
        source = ast.get_source_segment(self.source, node)
        self.assertIn('user.get("workspace_user_id")', source)
        self.assertIn('user.get("telegram_user_id")', source)
        self.assertNotIn("Form(", source)

    def test_legacy_task_lookup_is_disabled(self):
        node = self.functions["kling3_kie_task"]
        source = ast.get_source_segment(self.source, node)
        self.assertIn("get_current_workspace_user", source)
        self.assertIn("status_code=410", source)
        self.assertNotIn("get_kling3_kie_task(", source)


if __name__ == "__main__":
    unittest.main()
