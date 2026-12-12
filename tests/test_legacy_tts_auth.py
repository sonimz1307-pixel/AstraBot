"""Security regression tests for the legacy standalone TTS endpoint."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "app/routers/tts.py"


class LegacyTTSAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = SOURCE.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.functions = {n.name:n for n in cls.tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}

    def test_generate_requires_workspace_session(self):
        node = self.functions["generate"]
        args = {a.arg:a for a in node.args.args}
        self.assertIn("user", args)
        self.assertEqual(ast.unparse(node.args.defaults[-1].func), "Depends")
        self.assertEqual(ast.unparse(node.args.defaults[-1].args[0]), "get_current_workspace_user")

    def test_payload_cannot_supply_billing_identity(self):
        payload = next(n for n in self.tree.body if isinstance(n,ast.ClassDef) and n.name=="TTSGenerateIn")
        fields = {n.target.id for n in payload.body if isinstance(n,ast.AnnAssign) and isinstance(n.target,ast.Name)}
        self.assertNotIn("uid", fields)

    def test_user_id_comes_from_verified_session(self):
        node=self.functions["generate"]
        src=ast.get_source_segment(self.source,node)
        self.assertIn('user.get("workspace_user_id")',src)
        self.assertIn('user.get("telegram_user_id")',src)
        self.assertNotIn("payload.uid",src)
        self.assertNotIn("x_uid",src)
        self.assertNotIn("x_tg_initdata",src)


if __name__=="__main__":
    unittest.main()
