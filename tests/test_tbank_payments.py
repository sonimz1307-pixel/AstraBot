"""Offline flow checks. The signed bank API and storage are substituted at their boundaries."""
import hashlib
import os
import ssl
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx

from importlib.util import module_from_spec, spec_from_file_location

ROOT = Path(__file__).resolve().parents[1]
spec = spec_from_file_location("nabex_test_tbank", ROOT / "app/services/tbank_payments.py")
bank = module_from_spec(spec)
with patch.dict(sys.modules, billing_db=Mock(), yookassa_store=Mock(),
                **{"app.services.partner_program": Mock()}):
    spec.loader.exec_module(bank)

DELIVER_PARTNER = bank.deliver_partner

OID = "bb1cf703-dc09-46c0-ae80-9e254e27f1fd"
ORDER = {"id": OID, "user_id": 42, "amount_kopecks": 10000, "tokens": 10, "bank_payment_id": "31015",
         "plan_code": None, "duration_days": None, "terminal_key": "live-unit", "state": "pending", "next_check_at": "due"}
ENV = {"TBANK_TERMINAL_KEY": "live-unit", "TBANK_TERMINAL_PASSWORD": "fake-secret",
       "TBANK_TAXATION": "usn_income", "TBANK_VAT": "none"}


def proof(**updates):
    return {"OrderId": bank.bank_order_id(ORDER), "PaymentId": "31015", "Amount": 10000, "TerminalKey": "live-unit",
            "Success": True, "Status": "CONFIRMED", "ErrorCode": "0", **updates}


class Payments(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ENV, clear=True))
        self.db = self.enterContext(patch.object(bank, "supabase"))
        self.enterContext(patch.object(bank, "resolve_billing_user_id", side_effect=lambda n: n))
        self.apply = self.enterContext(patch.object(bank, "apply_confirmed"))
        self.partner = self.enterContext(patch.object(bank, "deliver_partner"))
        self.refund_snapshot = self.enterContext(patch.object(bank, "apply_payment_refund_snapshot"))
        self.confirm_message = self.enterContext(patch.object(bank.tbank_chat, "confirm_if_registered", new_callable=AsyncMock))
        self.finish = self.enterContext(patch.object(bank, "finish_delivery"))
        self.lookup = self.enterContext(patch.object(bank, "lookup", return_value=dict(ORDER)))

    def test_signature_official_notification_vector(self):
        data = {"TerminalKey": "1234567890DEMO", "OrderId": "000000", "Success": True, "Status": "AUTHORIZED",
                "PaymentId": "0000000", "ErrorCode": "0", "Amount": "1111", "CardId": "000000",
                "Pan": "200000******0000", "ExpDate": "1111", "RebillId": "000000", "Data": {"a": 7}}
        self.assertEqual(bank.signature(data, "11111111111"), "1c0964277d0213349243065a0d5b838b8e90d2d25f740d0f2767836e710e80c8")

    def test_availability_and_return_url(self):
        self.assertTrue(bank.checkout_available())
        for key, value in [("TBANK_TERMINAL_KEY", "123DEMO"), ("TBANK_TERMINAL_PASSWORD", ""),
                           ("TBANK_CHECKOUT_ENABLED", "off"), ("TBANK_TAXATION", ""), ("TBANK_VAT", "wrong")]:
            with self.subTest(key=key), patch.dict(os.environ, {key: value}):
                self.assertFalse(bank.checkout_available())
        self.assertEqual(bank.return_page("https://www.nabex.ru/?auth=private#token"), "https://www.nabex.ru/")
        self.assertEqual(bank.return_page("https://nabex.ru.bad.test/"), "https://nabex.ru/tariffs.html")
        self.assertFalse(bank.payment_page("https://pay.tbank.ru@other.test/pay"))

    async def test_read_status_checks_owner_and_does_not_reconcile(self):
        with patch.object(bank, "reconcile", new_callable=AsyncMock) as reconcile:
            self.assertEqual((await bank.read_buyer_status("tb-" + OID, 42))["status"], "pending")
            with self.assertRaises(PermissionError):
                await bank.read_buyer_status("tb-" + OID, 99)
        reconcile.assert_not_awaited()

    def test_checkout_host_returned_by_production_terminal(self):
        for host in ("pay.tbank-online.com", "pay.tbank.ru", "securepayments.tinkoff.ru"):
            self.assertTrue(bank.payment_page(f"https://{host}/session"))
        for url in ("http://pay.tbank-online.com/session", "https://pay.tbank-online.com:444/session",
                    "https://pay.tbank-online.com.other.test/session", "https://other.tbank-online.com/session",
                    "https://name@pay.tbank-online.com/session", "https://other.test\\.tbank.ru/session"):
            self.assertFalse(bank.payment_page(url), url)

    def test_bank_trusts_official_root_and_verifies_hostnames(self):
        context = bank.bank_tls_context()
        self.assertIs(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        fingerprints = {hashlib.sha256(cert).hexdigest() for cert in context.get_ca_certs(binary_form=True)}
        self.assertIn("d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31", fingerprints)
        with patch.object(httpx, "AsyncClient") as client:
            bank.bank_client()
            self.assertIs(client.call_args.kwargs["verify"], context)
            self.assertFalse(client.call_args.kwargs["follow_redirects"])

    async def test_init_actual_http_body_and_persist_before_return(self):
        sent = []
        def handler(req):
            import json
            body = json.loads(req.content)
            sent.append(body)
            self.assertEqual(req.url.path, "/v2/Init")
            self.assertEqual(body["Token"], bank.signature(body, ENV["TBANK_TERMINAL_PASSWORD"]))
            return httpx.Response(200, json=proof(Status="NEW", OrderId=body["OrderId"],
                                                   PaymentURL="https://pay.tbank-online.com/session"))
        transport = httpx.MockTransport(handler)
        cls = httpx.AsyncClient
        kwargs = dict(amount_rub=100, description="10 токенов", user_id=42, tokens=10, customer_email="a@example.ru",
                      return_url="https://nabex.ru/tariffs.html?auth=private", authenticated_user=True, payment_account="tbank")
        with patch.object(httpx, "AsyncClient", side_effect=lambda **kw: cls(transport=transport, **kw)):
            pid, url = await bank.create_payment(**kwargs)
            self.assertEqual(url, "https://pay.tbank-online.com/session")
            self.assertTrue(pid.startswith("tb-"))
            row = self.db.table.return_value.insert.call_args.args[0]
            self.assertEqual(pid, "tb-" + row["id"])
            self.assertEqual(row["bank_payment_id"], "31015")
            self.assertEqual(sent[0]["Amount"], 10000)
            self.assertEqual(sent[0]["PayType"], "O")
            self.assertEqual(sent[0]["Receipt"]["Email"], "a@example.ru")
            self.assertEqual(sent[0]["Receipt"]["Items"][0]["Amount"], 10000)
            self.assertEqual(sent[0]["SuccessURL"], "https://nabex.ru/tariffs.html")
            self.assertEqual(sent[0]["NotificationURL"], bank.NOTIFY)
            self.assertNotIn("Password", sent[0])
            self.db.table.return_value.insert.return_value.execute.side_effect = RuntimeError("offline")
            with self.assertRaises(RuntimeError):
                await bank.create_payment(**kwargs)

    async def test_telegram_return_uses_configured_bot_and_never_uses_client_url(self):
        with patch.dict(os.environ, {'TELEGRAM_BOT_USERNAME': '@NabexDemoBot'}):
            call = AsyncMock(side_effect=RuntimeError('stop before network'))
            with patch.object(bank, 'bank_call', call), self.assertRaises(RuntimeError):
                await bank.create_payment(amount_rub=65, description='5 токенов', user_id=42, tokens=5,
                                          customer_email='buyer@example.ru', return_url='https://invalid.example/',
                                          payment_account='tbank', authenticated_user=True, telegram_checkout=True)
            data = call.await_args.args[1]
            self.assertEqual(data['SuccessURL'], 'https://t.me/NabexDemoBot?start=cabinet')
            self.assertEqual(data['SuccessURL'], data['FailURL'])
            self.assertEqual(data['NotificationURL'], bank.NOTIFY)

    async def test_bank_error_fails_before_link(self):
        with patch.object(bank, "bank_call", new=AsyncMock(side_effect=RuntimeError("unavailable"))):
            with self.assertRaises(RuntimeError):
                await bank.create_payment(amount_rub=100, description="пакет", user_id=42, tokens=10,
                                          customer_email="a@example.ru", return_url=None,
                                          authenticated_user=True, payment_account="tbank")
            self.db.table.assert_not_called()

    def test_invalid_init_reports_field_and_host_without_private_data(self):
        response = proof(TerminalKey="private-terminal", PaymentURL="https://checkout.example/private-link?token=private")
        with self.assertLogs(bank.log, level="WARNING") as messages:
            bank.log_invalid_init(response, ORDER, response["PaymentURL"])
        message = messages.output[0]
        self.assertIn("'TerminalKey': 'mismatch'", message)
        self.assertIn("host=checkout.example", message)
        for value in ("private", ORDER["terminal_key"], ORDER["bank_payment_id"], ORDER["id"]):
            self.assertNotIn(value, message)

    async def test_confirmed_requires_matching_live_state(self):
        body = proof()
        body["Token"] = bank.signature(body, "fake-secret")
        for changed in [dict(Amount=9900), dict(PaymentId="777"), dict(OrderId="other"),
                        dict(TerminalKey="other"), dict(Currency="840"), dict(Status="AUTHORIZED")]:
            with self.subTest(changed=changed), patch.object(bank, "bank_call", new=AsyncMock(return_value=proof(**changed))):
                with self.assertRaises(RuntimeError):
                    await bank.handle_notice(body)
        self.apply.assert_not_called()
        with patch.object(bank, "bank_call", new=AsyncMock(return_value=proof())):
            await bank.handle_notice(body)
        self.apply.assert_called_once_with(ORDER)

    async def test_invalid_signature_amount_and_nonfinal_status(self):
        with self.assertRaises(PermissionError):
            await bank.handle_notice(proof(Token="0"*64))
        self.lookup.assert_not_called()
        for status in ("AUTHORIZED", "NEW"):
            body = proof(Status=status)
            body["Token"] = bank.signature(body, "fake-secret")
            await bank.handle_notice(body)
        self.lookup.assert_not_called()
        body = proof(Amount=9999)
        body["Token"] = bank.signature(body, "fake-secret")
        with self.assertRaises(RuntimeError):
            await bank.handle_notice(body)
        self.apply.assert_not_called()

    async def test_customer_ownership_and_cancellation(self):
        with patch.object(bank, "bank_call", new=AsyncMock(return_value=proof(Status="CANCELED"))) as call:
            with self.assertRaises(PermissionError):
                await bank.buyer_status("tb-" + OID, 53)
            call.assert_not_awaited()
            with patch.object(bank, "cancel_pending") as canceled:
                result = await bank.buyer_status("tb-" + OID, 42)
                self.assertEqual(result["status"], "canceled")
                canceled.assert_called_once()
        self.apply.assert_not_called()

    def test_partner_delivery_uses_stable_tbank_payment_identity(self):
        bank.apply_topup_event.reset_mock()
        DELIVER_PARTNER(ORDER)
        bank.apply_topup_event.assert_called_once_with(
            referred_user_id=42,
            source_payment_id="tb-" + OID,
            payment_amount_rub=100.0,
            purchased_tokens=10,
            payment_provider="tbank",
            meta={"payment_type": "topup"},
        )

    async def test_paid_order_retries_partner_without_new_credit(self):
        with patch.object(bank, "bank_call", new=AsyncMock()) as call:
            result = await bank.reconcile(dict(ORDER, state="applied"))
            self.assertEqual(result["status"], "applied")
            self.partner.assert_called_once()
            self.apply.assert_not_called()
            call.assert_not_awaited()

    async def test_failed_telegram_edit_preserves_retry_and_partner_processing(self):
        order = dict(ORDER, state="applied")
        self.confirm_message.side_effect = TimeoutError()
        self.assertEqual((await bank.reconcile(order))["status"], "applied")
        self.partner.assert_called_once_with(order)
        self.finish.assert_not_called()
        self.confirm_message.side_effect = None
        await bank.reconcile(order)
        self.finish.assert_called_once_with(order)
        self.apply.assert_not_called()

    async def test_full_refund_reverses_partner_commission_without_recrediting_order(self):
        order = dict(ORDER, state="applied", next_check_at=None)
        self.lookup.return_value = order
        notice = proof(Status="REFUNDED", Amount=0)
        notice["Token"] = bank.signature(notice, "fake-secret")
        proof_call = AsyncMock(return_value=proof(Status="REFUNDED", Amount=0))
        with patch.object(bank, "bank_call", proof_call), patch.dict(os.environ, {"TBANK_REFUNDS_WEBHOOK_ENABLED": "1"}):
            await bank.handle_notice(notice)
        proof_call.assert_awaited_once_with("GetState", {"PaymentId": ORDER["bank_payment_id"]})
        self.refund_snapshot.assert_called_once_with(
            provider_account="primary",
            snapshot_id="cumulative-10000",
            source_payment_id="tb-" + OID,
            cumulative_refunded_amount_rub=100.0,
            payment_amount_rub=100.0,
            currency="RUB",
            meta={"refund_status": "REFUNDED", "cumulative_refunded_kopecks": 10000},
        )
        self.apply.assert_not_called()
        self.partner.assert_not_called()

    async def test_partial_refund_uses_verified_cumulative_remaining_amount(self):
        order = dict(ORDER, state="applied", next_check_at=None)
        self.lookup.return_value = order
        notice = proof(Status="PARTIAL_REFUNDED", Amount=7500)
        notice["Token"] = bank.signature(notice, "fake-secret")
        proof_call = AsyncMock(return_value=proof(Status="PARTIAL_REFUNDED", Amount=7500))
        with patch.object(bank, "bank_call", proof_call), patch.dict(os.environ, {"TBANK_REFUNDS_WEBHOOK_ENABLED": "true"}):
            await bank.handle_notice(notice)
        self.refund_snapshot.assert_called_once_with(
            provider_account="primary",
            snapshot_id="cumulative-2500",
            source_payment_id="tb-" + OID,
            cumulative_refunded_amount_rub=25.0,
            payment_amount_rub=100.0,
            currency="RUB",
            meta={"refund_status": "PARTIAL_REFUNDED", "cumulative_refunded_kopecks": 2500},
        )
        self.apply.assert_not_called()
        self.partner.assert_not_called()

    async def test_repeated_partial_refund_notice_reuses_same_snapshot_identity(self):
        order = dict(ORDER, state="applied", next_check_at=None)
        self.lookup.return_value = order
        notice = proof(Status="PARTIAL_REFUNDED", Amount=7500)
        notice["Token"] = bank.signature(notice, "fake-secret")
        with patch.object(bank, "bank_call", new=AsyncMock(return_value=proof(Status="PARTIAL_REFUNDED", Amount=7500))), patch.dict(
            os.environ, {"TBANK_REFUNDS_WEBHOOK_ENABLED": "1"}
        ):
            await bank.handle_notice(notice)
            await bank.handle_notice(notice)
        self.assertEqual(self.refund_snapshot.call_count, 2)
        self.assertEqual(
            [call.kwargs["snapshot_id"] for call in self.refund_snapshot.call_args_list],
            ["cumulative-2500", "cumulative-2500"],
        )

    async def test_refund_notice_fails_closed_until_migration_flag_is_enabled(self):
        order = dict(ORDER, state="applied")
        self.lookup.return_value = order
        notice = proof(Status="REFUNDED", Amount=0)
        notice["Token"] = bank.signature(notice, "fake-secret")
        with patch.object(bank, "bank_call", new=AsyncMock()) as call, patch.dict(os.environ, {"TBANK_REFUNDS_WEBHOOK_ENABLED": "0"}):
            with self.assertRaisesRegex(RuntimeError, "refund reconciliation is disabled"):
                await bank.handle_notice(notice)
        call.assert_not_awaited()
        self.refund_snapshot.assert_not_called()

    async def test_refund_requires_successful_authoritative_getstate(self):
        order = dict(ORDER, state="applied", next_check_at=None)
        self.lookup.return_value = order
        notice = proof(Status="REFUNDED", Amount=0)
        notice["Token"] = bank.signature(notice, "fake-secret")
        bad_proof = proof(Status="REFUNDED", Amount=0)
        bad_proof["Success"] = False
        bad_proof["ErrorCode"] = "1"
        with patch.object(bank, "bank_call", new=AsyncMock(return_value=bad_proof)), patch.dict(
            os.environ, {"TBANK_REFUNDS_WEBHOOK_ENABLED": "1"}
        ):
            with self.assertRaisesRegex(RuntimeError, "successful refund state"):
                await bank.handle_notice(notice)
        self.refund_snapshot.assert_not_called()

    async def test_partial_refund_before_token_credit_requires_manual_reconciliation(self):
        self.lookup.return_value = dict(ORDER, state="pending")
        notice = proof(Status="PARTIAL_REFUNDED", Amount=7500)
        notice["Token"] = bank.signature(notice, "fake-secret")
        with patch.object(bank, "bank_call", new=AsyncMock(return_value=proof(Status="PARTIAL_REFUNDED", Amount=7500))), patch.dict(
            os.environ, {"TBANK_REFUNDS_WEBHOOK_ENABLED": "1"}
        ):
            with self.assertRaisesRegex(RuntimeError, "before payment credit"):
                await bank.handle_notice(notice)
        self.refund_snapshot.assert_not_called()
        self.apply.assert_not_called()

    async def test_full_refund_before_token_credit_cancels_pending_order(self):
        self.lookup.return_value = dict(ORDER, state="pending")
        notice = proof(Status="REFUNDED", Amount=0)
        notice["Token"] = bank.signature(notice, "fake-secret")
        with patch.object(bank, "bank_call", new=AsyncMock(return_value=proof(Status="REFUNDED", Amount=0))), patch.dict(
            os.environ, {"TBANK_REFUNDS_WEBHOOK_ENABLED": "1"}
        ), patch.object(bank, "cancel_pending") as canceled:
            await bank.handle_notice(notice)
        canceled.assert_called_once()
        self.refund_snapshot.assert_not_called()
        self.apply.assert_not_called()

    def test_chat_return_opens_bot_without_start_command(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_USERNAME": "@NabexDemoBot"}):
            self.assertEqual(bank.telegram_return_page(chat=True), "https://t.me/NabexDemoBot")

if __name__ == "__main__":
    unittest.main()
