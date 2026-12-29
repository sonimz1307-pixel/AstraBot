"""Exercise the Telegram payout handlers without starting the live bot."""
import ast
import asyncio
import logging
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx


class PayoutLookup(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).resolve().parents[1] / "main.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        names = {"PartnerPayoutStateUnavailable", "_partner_payout_resolve_user_id_sync",
                 "_partner_payout_resolve_user_id", "_start_partner_payout_flow",
                 "_partner_payout_history_text", "_partner_payout_handle_callback"}
        tree.body = [n for n in tree.body if getattr(n, "name", "") in names]
        assert len(tree.body) == len(names)
        cls.code = compile(tree, str(source), "exec")

    def setUp(self):
        db = Mock()
        self.query = db.table.return_value.select.return_value.eq.return_value
        self.read = self.query.limit.return_value.execute
        self.link = SimpleNamespace(data=[{"id": 91, "telegram_user_id": 17}])
        self.env = dict(globals(), sb=db, partner_rewards_mode=lambda: "rub", PARTNER_PAYOUT_RESOLVE_TIMEOUT_SEC=2,
                        PARTNER_MIN_PAYOUT_RUB=100, _set_mode=Mock(),
                        get_partner_dashboard=Mock(return_value={"stats": {"available_balance_rub": 500}}),
                        _partner_payout_set_state=AsyncMock(), tg_send_message=AsyncMock(),
                        create_partner_payout=Mock(side_effect=AssertionError))
        exec(self.code, self.env)
        self.lookup = self.env["_partner_payout_resolve_user_id"]
        self.error = self.env["PartnerPayoutStateUnavailable"]

    async def test_tokens_block_old_entry_points(self):
        self.env["partner_rewards_mode"] = lambda: "tokens"
        await self.env["_start_partner_payout_flow"](17, 17)
        await self.env["_partner_payout_handle_callback"](17, 17, "partner_payout:start")
        self.assertEqual(self.env["tg_send_message"].await_count, 2)
        self.read.assert_not_called()
        self.env["_partner_payout_set_state"].assert_not_awaited()
        self.env["create_partner_payout"].assert_not_called()

    async def test_transient_then_success(self):
        self.read.side_effect = [httpx.RemoteProtocolError("private"), self.link]
        with self.assertLogs(level="WARNING") as logs:
            await self.env["_partner_payout_handle_callback"](17, 17, "partner_payout:start")
        self.assertNotIn("private", str(logs.output))
        self.assertEqual(self.read.call_count, 2)
        self.query.limit.assert_called_with(2)
        self.env["get_partner_dashboard"].assert_called_once_with(91)
        state = self.env["_partner_payout_set_state"]
        state.assert_awaited_once()
        self.assertEqual(state.await_args.args[2]["partner_user_id"], 91)
        self.env["create_partner_payout"].assert_not_called()

    async def test_legacy_empty(self):
        self.read.return_value = SimpleNamespace(data=[])
        self.assertEqual(await self.lookup(17), 17)

    async def test_bad_rows(self):
        for rows in (None, {}, [None], [{}], [{"id": 0, "telegram_user_id": 17}],
                     [{"id": 9, "telegram_user_id": 23}], self.link.data * 2):
            with self.subTest(rows=rows):
                self.read.reset_mock()
                self.read.return_value = SimpleNamespace(data=rows)
                with self.assertRaises(self.error):
                    await self.lookup(17)
                self.read.assert_called_once()

    async def test_error_with_empty_data(self):
        self.read.return_value = SimpleNamespace(data=[], error="denied")
        with self.assertRaises(self.error):
            await self.lookup(17)

    async def test_denied(self):
        self.read.side_effect = PermissionError("private")
        await self.env["_start_partner_payout_flow"](17, 17)
        self.read.assert_called_once()
        self.env["get_partner_dashboard"].assert_not_called()
        self.env["_partner_payout_set_state"].assert_not_awaited()
        msg = self.env["tg_send_message"].await_args
        self.assertNotIn("private", str(msg))
        self.assertIn("partner_payout:start", str(msg))

    async def test_exhausted(self):
        self.read.side_effect = httpx.ReadTimeout("private")
        with self.assertRaises(self.error):
            await self.lookup(17)
        self.assertEqual(self.read.call_count, 2)

    async def test_deadline(self):
        self.env["PARTNER_PAYOUT_RESOLVE_TIMEOUT_SEC"] = 0.02
        self.read.side_effect = lambda: time.sleep(0.08) or self.link
        await self.env["_start_partner_payout_flow"](17, 17)
        self.env["get_partner_dashboard"].assert_not_called()
        self.env["_partner_payout_set_state"].assert_not_awaited()

    async def test_dashboard_not_retried(self):
        self.read.return_value = self.link
        self.env["get_partner_dashboard"].side_effect = httpx.ReadError("private")
        await self.env["_start_partner_payout_flow"](17, 17)
        self.env["get_partner_dashboard"].assert_called_once_with(91)
        self.assertNotIn("private", str(self.env["tg_send_message"].await_args))
        self.env["_partner_payout_set_state"].assert_not_awaited()

    async def test_history_safe(self):
        self.read.side_effect = ValueError("private")
        self.assertNotIn("private", await self.env["_partner_payout_history_text"](17))
        self.read.assert_called_once()
