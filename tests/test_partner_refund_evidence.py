import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from app.services import partner_refund_evidence as evidence


class ProviderEvidenceTests(unittest.TestCase):
    def test_amount_parser_uses_integer_kopecks(self):
        self.assertEqual(evidence._kop("12.34"), 1234)
        self.assertEqual(evidence._kop("0.00", allow_zero=True), 0)
        for value in ("-1.00", "1.001", "NaN", "bad"):
            with self.assertRaises(RuntimeError):
                evidence._kop(value)

    def test_refund_cannot_exceed_original_payment(self):
        with patch.object(evidence, "supabase", object()):
            with patch.object(evidence, "datetime") as clock:
                clock.now.return_value.isoformat.return_value = "2026-12-20T00:00:00+00:00"
                with self.assertRaises(RuntimeError):
                    evidence._write(provider="yookassa", payment_id="p1",
                                    status="succeeded", gross_kop=100,
                                    refunded_kop=101)

    def test_write_uses_restricted_rpc_and_no_raw_provider_payload(self):
        db = MagicMock()
        with patch.object(evidence, "supabase", db):
            result = evidence._write(provider="tbank", payment_id="123",
                                     status="CONFIRMED", gross_kop=1000,
                                     refunded_kop=0)
        self.assertTrue(result["ok"])
        db.rpc.assert_called_once()
        name, args = db.rpc.call_args.args
        self.assertEqual(name, "nabex_record_provider_refund_evidence")
        self.assertEqual(args["p_payment_id"], "123")
        self.assertNotIn("raw_payload", args)
        self.assertFalse(args["p_refund_detected"])
        db.rpc.return_value.execute.assert_called_once()




class ProviderRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def _tbank(self, proof):
        db = MagicMock()
        order = {"id": "order-uuid", "bank_payment_id": "123456", "terminal_key": "terminal",
                 "amount_kopecks": 12345, "state": "applied"}
        db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [order]
        with patch.object(evidence, "supabase", db), \
             patch.object(evidence, "bank_call", new=AsyncMock(return_value=proof)), \
             patch.object(evidence, "matches_order", return_value=True), \
             patch.object(evidence, "_write", return_value={"ok": True}) as write:
            result = await evidence.refresh_tbank_evidence("order-uuid")
        return result, write

    async def test_reduced_reversal_is_audit_only_and_requires_matching_identity(self):
        order = {"id": "00000000-0000-0000-0000-000000000001",
                 "bank_payment_id": "123456", "terminal_key": "terminal",
                 "amount_kopecks": 12345, "state": "applied"}
        proof = {"Status": "PARTIAL_REVERSED", "Amount": 10000,
                 "TerminalKey": "terminal", "PaymentId": "123456",
                 "OrderId": "nbx-" + order["id"].replace("-", "")}
        self.assertFalse(evidence.matches_order(proof, order))
        for change in ({"PaymentId": "other"}, {"Amount": 12346}, {"Currency": "USD"},
                       {"Status": "CONFIRMED"}, {"OrderId": "other"}, {"TerminalKey": "other"}):
            self.assertFalse(evidence.matches_order({**proof, **change}, order, refund_audit=True))
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [order]
        with patch.object(evidence, "supabase", db), patch.object(
                evidence, "bank_call", new=AsyncMock(return_value=proof)):
            await evidence.refresh_tbank_evidence(order["id"])
        args = db.rpc.call_args.args[1]
        self.assertTrue(args["p_refund_detected"])
        self.assertEqual(args["p_refunded_amount_kop"], 0)

    async def test_tbank_partial_refund_is_detected_without_inventing_exact_amount(self):
        proof = {"Status": "PARTIAL_REFUNDED", "Amount": 10000, "Currency": 643}
        _, write = await self._tbank(proof)
        self.assertEqual(write.call_args.kwargs["gross_kop"], 12345)
        self.assertEqual(write.call_args.kwargs["refunded_kop"], 0)
        self.assertTrue(write.call_args.kwargs["refund_detected"])

    async def test_tbank_getstate_without_currency_uses_rub_terminal_default(self):
        proof = {"Status": "CONFIRMED", "Amount": 12345}
        db = MagicMock()
        order = {"id": "order-uuid", "bank_payment_id": "123456", "terminal_key": "terminal",
                 "amount_kopecks": 12345, "state": "applied"}
        db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [order]
        with patch.object(evidence, "supabase", db), \
             patch.object(evidence, "bank_call", new=AsyncMock(return_value=proof)), \
             patch.object(evidence, "matches_order", return_value=True), \
             patch.object(evidence, "_write", return_value={"ok": True}) as write:
            await evidence.refresh_tbank_evidence("order-uuid")
        self.assertEqual(write.call_args.kwargs["gross_kop"], 12345)
        self.assertEqual(write.call_args.kwargs["refunded_kop"], 0)

    async def test_tbank_wrong_currency_fails_closed(self):
        proof = {"Status": "CONFIRMED", "Amount": 12345, "Currency": "USD"}
        db = MagicMock()
        order = {"id": "order-uuid", "bank_payment_id": "123456", "terminal_key": "terminal",
                 "amount_kopecks": 12345, "state": "applied"}
        db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [order]
        with patch.object(evidence, "supabase", db), \
             patch.object(evidence, "bank_call", new=AsyncMock(return_value=proof)), \
             patch.object(evidence, "matches_order", return_value=True), \
             patch.object(evidence, "_write") as write:
            with self.assertRaisesRegex(RuntimeError, "currency mismatch"):
                await evidence.refresh_tbank_evidence("order-uuid")
        write.assert_not_called()

    async def test_yookassa_partial_refund_is_preserved(self):
        payment = {"id": "yk-123", "status": "succeeded",
                   "amount": {"value": "123.45", "currency": "RUB"},
                   "refunded_amount": {"value": "23.45", "currency": "RUB"},
                   "captured_at": "2026-12-20T00:00:00Z"}
        with patch.object(evidence, "get_yookassa_payment_intent", return_value={"amount_rub": 123.45}), \
             patch.object(evidence, "intent_account", return_value="shop"), \
             patch.object(evidence, "fetch_yookassa_payment", new=AsyncMock(return_value=payment)), \
             patch.object(evidence, "supabase", MagicMock()) as db:
            await evidence.refresh_yookassa_evidence("yk-123")
        args = db.rpc.call_args.args[1]
        self.assertEqual(args["p_gross_amount_kop"], 12345)
        self.assertEqual(args["p_refunded_amount_kop"], 2345)
        self.assertTrue(args["p_refund_detected"])



class PartnerTokenAuditSweepTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_audit_makes_no_provider_or_database_calls(self):
        with patch.dict("os.environ", {
            "PARTNER_REWARDS_MODE": "rub",
            "PARTNER_TOKEN_REFUND_AUDIT_ENABLED": "1",
        }, clear=False), patch.object(evidence, "supabase") as db, \
             patch.object(evidence, "refresh_tbank_evidence", new=AsyncMock()) as tbank, \
             patch.object(evidence, "refresh_yookassa_evidence", new=AsyncMock()) as yookassa:
            result = await evidence.refresh_due_partner_token_evidence()
        self.assertFalse(result["enabled"])
        db.rpc.assert_not_called()
        tbank.assert_not_awaited()
        yookassa.assert_not_awaited()

    async def test_audit_refreshes_both_providers_and_reports_failures(self):
        db = MagicMock()
        db.rpc.return_value.execute.return_value.data = [
            {"provider": "tbank", "payment_id": "1001", "order_id": "order-1"},
            {"provider": "yookassa", "payment_id": "yk-2", "order_id": None},
            {"provider": "unknown", "payment_id": "bad", "order_id": None},
        ]
        with patch.dict("os.environ", {
            "PARTNER_REWARDS_MODE": "tokens",
            "PARTNER_TOKEN_REFUND_AUDIT_ENABLED": "true",
        }, clear=False), patch.object(evidence, "supabase", db), \
             patch.object(evidence, "refresh_tbank_evidence", new=AsyncMock(return_value={"ok": True})) as tbank, \
             patch.object(evidence, "refresh_yookassa_evidence", new=AsyncMock(return_value={"ok": True})) as yookassa:
            result = await evidence.refresh_due_partner_token_evidence(limit=999)
        self.assertEqual(result["checked"], 3)
        self.assertEqual(result["refreshed"], 2)
        self.assertEqual(result["failed"], 1)
        db.rpc.assert_called_once_with(
            "nabex_list_partner_token_payments_for_refund_audit", {"p_limit": 500}
        )
        tbank.assert_awaited_once_with("order-1")
        yookassa.assert_awaited_once_with("yk-2")

    async def test_missing_tbank_order_is_failed_closed(self):
        db = MagicMock()
        db.rpc.return_value.execute.return_value.data = [
            {"provider": "tbank", "payment_id": "1001", "order_id": None},
        ]
        with patch.dict("os.environ", {
            "PARTNER_REWARDS_MODE": "tokens",
            "PARTNER_TOKEN_REFUND_AUDIT_ENABLED": "1",
        }, clear=False), patch.object(evidence, "supabase", db):
            result = await evidence.refresh_due_partner_token_evidence()
        self.assertEqual(result["failed"], 1)
        self.assertFalse(result["ok"])


class PartnerRefundAuditWorkerWiringTests(unittest.TestCase):
    def test_worker_audit_is_explicitly_gated_and_uses_distributed_lease(self):
        source = (Path(__file__).resolve().parents[1] / "worker_chat.py").read_text()
        start = source.index("async def _run_partner_token_refund_audit_once")
        end = source.index("async def _partner_token_refund_audit_loop", start)
        once = source[start:end]
        self.assertIn("PARTNER_TOKEN_REFUND_AUDIT_ENABLED", once)
        self.assertIn('mode != "tokens"', once)
        self.assertIn('return {"ok": True, "enabled": False', once)
        self.assertIn('_redis_lock("partner-token-refund-audit")', once)
        self.assertIn("_assert_chat_lock_owned(lease)", once)
        self.assertIn("refresh_due_partner_token_evidence", once)

    def test_worker_audit_has_bounded_batch_and_interval(self):
        source = (Path(__file__).resolve().parents[1] / "worker_chat.py").read_text()
        start = source.index("async def _run_partner_token_refund_audit_once")
        end = source.index("async def main()", start)
        audit = source[start:end]
        self.assertIn("PARTNER_TOKEN_REFUND_AUDIT_BATCH_SIZE", audit)
        self.assertIn('"PARTNER_TOKEN_REFUND_AUDIT_INTERVAL_SEC", "120"', audit)
        self.assertIn('"PARTNER_TOKEN_REFUND_AUDIT_BATCH_SIZE", "25"', audit)
        self.assertIn("max(30, min(interval, 300))", audit)
        self.assertIn("_partner_token_refund_audit_loop()", source[source.index("async def main()"):])


if __name__ == "__main__":
    unittest.main()
