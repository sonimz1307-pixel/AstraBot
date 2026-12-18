import ast
import unittest
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[1] / "app" / "routers" / "web_workspace_api.py"


class WorkspaceVoiceHistoryPayloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = SOURCE.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.functions = {
            node.name: node
            for node in ast.walk(cls.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

    def card_fields(self):
        helper = self.functions["_serialize_workspace_voice_history_card"]
        field_tuple = next(
            node for node in ast.walk(helper)
            if isinstance(node, ast.Tuple)
            and all(isinstance(item, ast.Constant) and isinstance(item.value, str) for item in node.elts)
        )
        return {item.value for item in field_tuple.elts}

    def test_voice_cards_keep_fields_used_by_history_ui(self):
        fields = self.card_fields()
        for required in (
            "id", "voice_name", "text", "status", "output_format",
            "created_at", "completed_at",
        ):
            self.assertIn(required, fields)

    def test_voice_cards_preserve_audio_and_startup_restore_fields(self):
        fields = self.card_fields()
        for required in (
            "audio_url", "download_url", "model", "voice_id", "error_message",
        ):
            self.assertIn(required, fields)

    def test_voice_history_list_uses_compact_serializer(self):
        endpoint = self.functions["workspace_tts_history"]
        calls = [
            node for node in ast.walk(endpoint)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_serialize_workspace_voice_history_card"
        ]
        self.assertEqual(len(calls), 1)

    def test_voice_detail_endpoint_keeps_full_serializer(self):
        endpoint = self.functions["workspace_tts_history_item"]
        calls = [
            node for node in ast.walk(endpoint)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_serialize_workspace_voice_generation"
        ]
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
