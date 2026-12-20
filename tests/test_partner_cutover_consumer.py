import ast
import asyncio
import os
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


class ConsumerTests(unittest.IsolatedAsyncioTestCase):
    async def test_telegram_owner(self):
        tree = ast.parse(Path("worker_tg_update.py").read_text())
        tree.body = [f for f in tree.body if isinstance(f, ast.AsyncFunctionDef) and f.name == "run_worker"]
        loop, slot, audit = AsyncMock(), AsyncMock(), AsyncMock()
        scope = dict(asyncio=asyncio, os=os, main_loop=loop, telegram_http_pool=nullcontext)
        exec(compile(tree, "worker_tg_update.py", "exec"), scope)
        worker = SimpleNamespace(_partner_events_worker_slot=slot, _partner_token_refund_audit_loop=audit)
        with patch.dict(sys.modules, worker_chat=worker), patch.dict(os.environ, {}, clear=True):
            await scope["run_worker"]()
            os.environ["PARTNER_EVENTS_OWNER"] = "telegram"
            await scope["run_worker"]()
            slot.assert_not_awaited()
            audit.assert_not_awaited()
            for key in ("TBANK_TERMINAL_KEY", "TBANK_TERMINAL_PASSWORD", "YOOKASSA_SHOP_ID",
                        "YOOKASSA_SECRET_KEY", "YOOKASSA_NEW_SHOP_ID", "YOOKASSA_NEW_SECRET_KEY"):
                os.environ[key] = "fixture"
            await scope["run_worker"]()
            slot.assert_awaited_once_with(0)
            audit.assert_awaited_once_with()
            self.assertEqual(loop.await_count, 3)

    def test_chat_ownership(self):
        tree = ast.parse(Path("worker_chat.py").read_text())
        gate = next(n for n in ast.walk(tree) if isinstance(n, ast.IfExp)
                    and "PARTNER_EVENTS_OWNER" in ast.unparse(n.test))
        scope = dict(os=os, _partner_events_worker_slot=lambda _: "events",
                     _partner_token_refund_audit_loop=lambda: "audit")
        with patch.dict(os.environ, {}, clear=True):
            expr = compile(ast.Expression(gate), "worker_chat.py", "eval")
            self.assertEqual(eval(expr, scope), ("events", "audit"))
            os.environ["PARTNER_EVENTS_OWNER"] = "telegram"
            self.assertEqual(eval(expr, scope), ())
