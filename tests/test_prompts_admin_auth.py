"""Security regression tests for prompts-admin authentication.

Extracts the small auth function so tests do not import Supabase or call live services.
"""
import ast
import hmac
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "app/routers/prompts_admin.py"


class HTTPException(Exception):
    def __init__(self, status_code, detail):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


class PromptsAdminAuthTests(unittest.TestCase):
    def setUp(self):
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        node = next(
            n for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "_require_admin"
        )
        node.decorator_list = []
        self.scope = {
            "Dict": dict,
            "Any": object,
            "HTTPException": HTTPException,
            "ADMIN_IDS": {12345},
            "ADMIN_TOKEN": "test-admin-secret",
            "hmac": hmac,
            "_check_telegram_init_data": lambda value: {
                "data": {}, "user": {"id": 12345}
            },
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), "exec"), self.scope)

    def auth(self, **kwargs):
        return self.scope["_require_admin"](
            x_tg_initdata=kwargs.get("init_data", ""),
            x_admin_token=kwargs.get("token", ""),
            x_uid=kwargs.get("uid", ""),
        )

    def test_uid_only_is_rejected_even_for_admin_id(self):
        with self.assertRaises(HTTPException) as error:
            self.auth(uid="12345")
        self.assertEqual(error.exception.status_code, 401)

    def test_uid_only_is_rejected_for_unknown_id(self):
        with self.assertRaises(HTTPException) as error:
            self.auth(uid="99999")
        self.assertEqual(error.exception.status_code, 401)

    def test_valid_admin_token_is_accepted(self):
        result = self.auth(token="test-admin-secret", uid="12345")
        self.assertEqual(result["user"]["id"], 12345)
        self.assertEqual(result["user"]["auth"], "admin_token")

    def test_valid_admin_token_without_uid_is_accepted(self):
        result = self.auth(token="test-admin-secret")
        self.assertEqual(result["user"]["auth"], "admin_token")

    def test_admin_token_with_non_admin_uid_is_rejected(self):
        with self.assertRaises(HTTPException) as error:
            self.auth(token="test-admin-secret", uid="99999")
        self.assertEqual(error.exception.status_code, 403)

    def test_invalid_admin_token_is_rejected(self):
        with self.assertRaises(HTTPException) as error:
            self.auth(token="wrong", uid="12345")
        self.assertEqual(error.exception.status_code, 401)

    def test_valid_telegram_init_data_path_is_preserved(self):
        result = self.auth(init_data="signed-telegram-payload")
        self.assertEqual(result["user"]["id"], 12345)


if __name__ == "__main__":
    unittest.main()
