"""Isolated tests for authenticated NABEX profile preference persistence.

The route functions are extracted from the router module so Redis and auth
remain deterministic local stubs; no live account or external service is used.
"""
import ast
import json
import unittest
from pathlib import Path
from typing import Any, Dict


ROOT = Path(__file__).resolve().parents[1]
ROUTER = ROOT / "app/routers/web_workspace_api.py"


class HTTPException(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


class FakeRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value):
        self.values[key] = value


class ProfilePreferencePersistenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.redis = FakeRedis()

        async def get_redis():
            return self.redis

        tree = ast.parse(ROUTER.read_text(encoding="utf-8"))
        names = {
            "_workspace_profile_preferences_key",
            "_normalize_workspace_profile_preferences",
            "workspace_profile_preferences_get",
            "workspace_profile_preferences_update",
        }
        selected = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
                node.decorator_list = []
                selected.append(node)
        scope = {
            "Any": Any,
            "Dict": Dict,
            "HTTPException": HTTPException,
            "WORKSPACE_PROFILE_PREFERENCES_KEY_PREFIX": "nabex:profile-preferences:v1",
            "json": json,
            "Depends": lambda dependency: None,
            "get_current_workspace_user": lambda: None,
            "get_redis": get_redis,
        }
        exec(compile(ast.Module(body=selected, type_ignores=[]), str(ROUTER), "exec"), scope)
        self.scope = scope

    async def test_preferences_round_trip_for_same_account(self):
        user = {"workspace_user_id": 101}
        payload = {
            "language": "en",
            "theme": "light",
            "density": "compact",
            "start_page": "workspace",
            "notify_generation": False,
            "product_updates": True,
        }
        saved = await self.scope["workspace_profile_preferences_update"](payload, user=user)
        loaded = await self.scope["workspace_profile_preferences_get"](user=user)
        self.assertEqual(saved["preferences"], payload)
        self.assertEqual(loaded["preferences"], payload)

    async def test_accounts_have_isolated_preference_records(self):
        first = {"workspace_user_id": 101}
        second = {"workspace_user_id": 202}
        await self.scope["workspace_profile_preferences_update"](
            {"language": "en", "density": "compact"}, user=first
        )
        first_loaded = await self.scope["workspace_profile_preferences_get"](user=first)
        second_loaded = await self.scope["workspace_profile_preferences_get"](user=second)
        self.assertEqual(first_loaded["preferences"]["language"], "en")
        self.assertEqual(first_loaded["preferences"]["theme"], "dark")
        self.assertEqual(second_loaded["preferences"]["language"], "ru")
        self.assertEqual(second_loaded["preferences"]["theme"], "dark")
        self.assertNotEqual(
            self.scope["_workspace_profile_preferences_key"](101),
            self.scope["_workspace_profile_preferences_key"](202),
        )

    async def test_missing_account_is_rejected(self):
        with self.assertRaises(HTTPException) as error:
            await self.scope["workspace_profile_preferences_get"](user={})
        self.assertEqual(error.exception.status_code, 401)

    async def test_invalid_values_are_rejected(self):
        for payload in (
            {"language": "fr"},
            {"theme": "sepia"},
            {"density": "spacious"},
            {"start_page": "billing"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(HTTPException) as error:
                    await self.scope["workspace_profile_preferences_update"](
                        payload, user={"workspace_user_id": 101}
                    )
                self.assertEqual(error.exception.status_code, 422)

    async def test_boolean_preferences_are_normalized_strictly(self):
        result = self.scope["_normalize_workspace_profile_preferences"]({
            "notify_generation": "yes",
            "product_updates": 1,
        })
        self.assertFalse(result["notify_generation"])
        self.assertFalse(result["product_updates"])


if __name__ == "__main__":
    unittest.main()
