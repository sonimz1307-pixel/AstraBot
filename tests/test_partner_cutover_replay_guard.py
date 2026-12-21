import ast
import asyncio
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch


class ReplayGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_token_route_requires_confirmed_delivery(self):
        source = Path("worker_chat.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        tree.body = [node for node in tree.body
                     if isinstance(node, ast.AsyncFunctionDef)
                     and node.name == "process_partner_event"]
        scope = {"asyncio": asyncio, "os": os, "Dict": dict, "Any": object,
                 "_job_kind": lambda job: job["kind"]}
        exec(compile(tree, "worker_chat.py", "exec"), scope)
        credit = AsyncMock()
        resolve = Mock(return_value={"route": "tokens", "payment_id": "native-id"})
        modules = {
            "billing_db": types.SimpleNamespace(supabase=object()),
            "app.services.partner_token_delivery": types.SimpleNamespace(deliver_token_reward=credit),
            "app.services.partner_cutover_lookup": types.SimpleNamespace(resolve_payment=resolve),
        }
        job = {"kind": "partner_topup", "payment_provider": "tbank",
               "source_payment_id": "fixture", "requires_token_routing": True}
        with patch.dict(sys.modules, modules), patch.dict(os.environ, {"PARTNER_REWARDS_MODE": "tokens"}):
            for response in (None, {"ok": False}, {"ok": True}):
                with self.subTest(response=response):
                    credit.reset_mock()
                    credit.return_value = response
                    if response == {"ok": True}:
                        await scope["process_partner_event"](job)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "delivery not confirmed"):
                            await scope["process_partner_event"](job)
                    credit.assert_awaited_once_with("tbank", "native-id")

    async def test_pre_cutover_and_unknown_routes_never_credit_tokens(self):
        source = Path("worker_chat.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        tree.body = [node for node in tree.body
                     if isinstance(node, ast.AsyncFunctionDef)
                     and node.name == "process_partner_event"]
        scope = {"asyncio": asyncio, "os": os, "Dict": dict, "Any": object,
                 "_job_kind": lambda job: job["kind"]}
        exec(compile(tree, "worker_chat.py", "exec"), scope)
        credit = AsyncMock()
        resolve = Mock()
        modules = {
            "billing_db": types.SimpleNamespace(supabase=object()),
            "app.services.partner_token_delivery": types.SimpleNamespace(deliver_token_reward=credit),
            "app.services.partner_cutover_lookup": types.SimpleNamespace(resolve_payment=resolve),
        }
        with patch.dict(sys.modules, modules), patch.dict(os.environ, {"PARTNER_REWARDS_MODE": "tokens"}):
            for route in ("rub", "review"):
                with self.subTest(route=route):
                    resolve.return_value = {"route": route, "payment_id": "fixture"}
                    with self.assertRaisesRegex(RuntimeError, "cutover review"):
                        await scope["process_partner_event"]({
                            "kind": "partner_topup", "payment_provider": "yookassa",
                            "source_payment_id": "fixture", "requires_token_routing": True,
                        })
                    credit.assert_not_awaited()
