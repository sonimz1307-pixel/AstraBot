import ast
import unittest
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[1] / "app" / "routers" / "web_workspace_api.py"


class WorkspaceImageHistoryPayloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = SOURCE.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.functions = {
            node.name: node
            for node in ast.walk(cls.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

    def test_history_cards_use_only_card_fields(self):
        helper = self.functions["_serialize_workspace_image_history_card"]
        returned_dict_comprehensions = [
            node for node in ast.walk(helper)
            if isinstance(node, ast.DictComp)
        ]
        self.assertEqual(len(returned_dict_comprehensions), 1)
        field_tuple = next(
            node for node in ast.walk(helper)
            if isinstance(node, ast.Tuple)
            and all(isinstance(item, ast.Constant) and isinstance(item.value, str) for item in node.elts)
        )
        fields = {item.value for item in field_tuple.elts}
        self.assertEqual(
            fields,
            {
                "id", "provider", "model", "prompt", "status", "preset_slug",
                "image_url", "download_url", "after_image_url", "thumbnail_url",
                "created_at", "completed_at",
            },
        )

    def test_history_list_uses_compact_card_serializer(self):
        endpoint = self.functions["workspace_image_history"]
        calls = [
            node for node in ast.walk(endpoint)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_serialize_workspace_image_history_card"
        ]
        self.assertEqual(len(calls), 1)

    def test_detail_endpoint_keeps_full_image_serializer(self):
        endpoint = self.functions["workspace_image_history_item"]
        calls = [
            node for node in ast.walk(endpoint)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_serialize_workspace_image_generation"
        ]
        self.assertEqual(len(calls), 1)

    def test_card_keeps_all_frontend_image_history_title_and_preview_fields(self):
        helper = self.functions["_serialize_workspace_image_history_card"]
        fields = {
            item.value
            for node in ast.walk(helper)
            if isinstance(node, ast.Tuple)
            for item in node.elts
            if isinstance(item, ast.Constant) and isinstance(item.value, str)
        }
        for required in ("id", "provider", "model", "prompt", "status", "preset_slug",
                         "image_url", "download_url", "after_image_url", "created_at", "completed_at"):
            self.assertIn(required, fields)


if __name__ == "__main__":
    unittest.main()
