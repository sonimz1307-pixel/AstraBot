import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "app" / "routers" / "web_workspace_api.py"


class WorkspaceHistorySignedUrlPerformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = SOURCE.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.functions = {
            node.name: node
            for node in ast.walk(cls.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

    def test_video_serializer_defaults_to_signed_urls_for_single_item(self):
        serializer = self.functions["_serialize_workspace_generation"]
        args = serializer.args
        names = [arg.arg for arg in args.kwonlyargs]
        self.assertIn("include_access_urls", names)
        index = names.index("include_access_urls")
        self.assertIsInstance(args.kw_defaults[index], ast.Constant)
        self.assertIs(args.kw_defaults[index].value, True)

    def test_history_list_skips_signed_url_generation(self):
        endpoint = self.functions["workspace_history"]
        calls = [
            node for node in ast.walk(endpoint)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_serialize_workspace_generation"
        ]
        self.assertTrue(calls, "Video history endpoint must serialize generation rows")
        self.assertTrue(
            all(
                any(
                    keyword.arg == "include_access_urls"
                    and isinstance(keyword.value, ast.Constant)
                    and keyword.value.value is False
                    for keyword in call.keywords
                )
                for call in calls
            ),
            "Every video history-list serialization must skip signed URL generation",
        )

    def test_single_history_item_keeps_signed_url_generation(self):
        endpoint = self.functions["workspace_history_item"]
        calls = [
            node for node in ast.walk(endpoint)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_serialize_workspace_generation"
        ]
        self.assertEqual(len(calls), 1)
        self.assertFalse(
            any(keyword.arg == "include_access_urls" for keyword in calls[0].keywords),
            "Opening one history item must retain the existing signed media URL behavior",
        )

    def test_signed_url_helper_is_only_in_enabled_serializer_branch(self):
        serializer = self.functions["_serialize_workspace_generation"]
        branches = [
            node for node in ast.walk(serializer)
            if isinstance(node, ast.IfExp)
            and isinstance(node.test, ast.Name)
            and node.test.id == "include_access_urls"
        ]
        self.assertEqual(len(branches), 1)
        helper_calls = [
            node for node in ast.walk(branches[0].body)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_build_workspace_video_access_urls"
        ]
        self.assertEqual(len(helper_calls), 1)


if __name__ == "__main__":
    unittest.main()
