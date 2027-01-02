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
        tree = ast.parse(Path("worker_tg_update.py").read_text(encoding="utf-8"))
        tree.body = [f for f in tree.body if isinstance(f, ast.AsyncFunctionDef) and f.name == "_run_consumers"]
        loop, slot, audit = AsyncMock(), AsyncMock(), AsyncMock()
        intake = object()
        scope = dict(asyncio=asyncio, os=os, main_loop=loop, telegram_http_pool=nullcontext)
        exec(compile(tree, "worker_tg_update.py", "exec"), scope)
        worker = SimpleNamespace(_partner_events_worker_slot=slot, _partner_token_refund_audit_loop=audit)
        health = SimpleNamespace(report_once=AsyncMock())
        modules = {"worker_chat": worker, "app.services.partner_queue_health": health}
        with patch.dict(sys.modules, modules), patch.dict(os.environ, {}, clear=True):
            await scope["_run_consumers"](intake)
            os.environ["PARTNER_EVENTS_OWNER"] = "telegram"
            await scope["_run_consumers"](intake)
            slot.assert_not_awaited()
            audit.assert_not_awaited()
            for key in ("TBANK_TERMINAL_KEY", "TBANK_TERMINAL_PASSWORD", "YOOKASSA_SHOP_ID",
                        "YOOKASSA_SECRET_KEY", "YOOKASSA_NEW_SHOP_ID", "YOOKASSA_NEW_SECRET_KEY"):
                os.environ[key] = "fixture"
            await scope["_run_consumers"](intake)
            slot.assert_awaited_once_with(0, intake)
            audit.assert_awaited_once_with()
            health.report_once.assert_awaited_once_with()
            self.assertEqual(loop.await_count, 3)
            self.assertTrue(all(call.args == (intake,) for call in loop.await_args_list))

    def test_chat_ownership(self):
        tree = ast.parse(Path("worker_chat.py").read_text(encoding="utf-8"))
        gate = next(n for n in ast.walk(tree) if isinstance(n, ast.IfExp)
                    and "PARTNER_EVENTS_OWNER" in ast.unparse(n.test))
        scope = dict(os=os, _partner_events_worker_slot=lambda _: "events",
                     _partner_token_refund_audit_loop=lambda: "audit")
        with patch.dict(os.environ, {}, clear=True):
            expr = compile(ast.Expression(gate), "worker_chat.py", "eval")
            self.assertEqual(eval(expr, scope), ("events", "audit"))
            os.environ["PARTNER_EVENTS_OWNER"] = "telegram"
            self.assertEqual(eval(expr, scope), ())

    async def test_health_is_redacted_and_preserves_unknown_lag(self):
        from app.services.partner_queue_health import snapshot
        client = SimpleNamespace(
            info=AsyncMock(side_effect=RuntimeError("secret")),
            xlen=AsyncMock(return_value=4), llen=AsyncMock(return_value=0),
            xinfo_groups=AsyncMock(return_value=[dict(name="secret",pending=2,lag=None)]),
            xinfo_consumers=AsyncMock(return_value=[dict(name="secret",idle=100),dict(idle=31000)]))
        result = await snapshot(client, "s", "secret", "l", "ds", "dl")
        self.assertNotIn("secret", str(result))
        self.assertEqual((result["pending"],result["lag"],result["recent_30s"]), (2,"unknown",1))
        client.xinfo_groups.return_value = []
        self.assertEqual((await snapshot(client, "s", "g", "l", "ds", "dl"))["group"],"missing")
