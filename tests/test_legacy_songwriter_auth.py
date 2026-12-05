"""Regression tests for the legacy songwriter endpoint authentication."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "app/routers/songwriter.py"


class LegacySongwriterAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = SOURCE.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.functions = {n.name:n for n in cls.tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}

    def test_endpoint_requires_workspace_session(self):
        node=self.functions["songwriter_lyrics"]
        args={a.arg:a for a in node.args.args}
        self.assertIn("user",args)
        self.assertEqual(ast.unparse(node.args.defaults[-1].func),"Depends")
        self.assertEqual(ast.unparse(node.args.defaults[-1].args[0]),"get_current_workspace_user")

    def test_session_identity_is_available_and_request_body_has_no_user_id(self):
        node=self.functions["songwriter_lyrics"]
        src=ast.get_source_segment(self.source,node)
        self.assertIn("user: Dict[str, Any]",src)
        payload=next(n for n in self.tree.body if isinstance(n,ast.ClassDef) and n.name=="SongwriterPayload")
        fields={n.target.id for n in payload.body if isinstance(n,ast.AnnAssign) and isinstance(n.target,ast.Name)}
        self.assertNotIn("user_id",fields)
        self.assertNotIn("telegram_user_id",fields)


if __name__=="__main__":
    unittest.main()
