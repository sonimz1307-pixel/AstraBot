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
        self.confirm_message = self.enterContext(patch.object(bank.tbank_chat, "confirm_if_registered", new_callable=AsyncMock))
        self.finish = self.enterContext(patch.object(bank, "finish_delivery"))
        self.lookup = self.enterContext(patch.object(bank, "lookup", return_value=dict(ORDER)))

    async def test_nano_banana_pack_checkout_preserves_kopecks(self):
        async def init(method, fields):
            self.assertEqual(method, "Init")
            self.assertEqual(fields["Amount"], 4970)
            self.assertEqual(fields["Receipt"]["Items"][0]["Amount"], 4970)
            return {
                "OrderId": fields["OrderId"], "TerminalKey": "live-unit", "Amount": 4970,
                "PaymentId": "31015", "PaymentURL": "https://pay.tbank.ru/pay",
            }

        with patch.object(bank, "bank_call", side_effect=init):
            await bank.create_payment(
                amount_rub=None, tokens=0, nbp_1k_pack=True, payment_account="tbank",
                authenticated_user=True, description="10 изображений 1K",
                user_id=42, customer_email="test@example.com", return_url=None,
            )
        [order] = self.db.table.return_value.insert.call_args.args
        self.assertEqual((order["nbp_1k_pack"], order["tokens"], order["amount_kopecks"]), (True, 0, 4970))

    async def test_nano_banana_pack_reconcile_uses_verified_full_refund(self):
        order = dict(ORDER, nbp_1k_pack=True, amount_kopecks=4970, tokens=0, state="applied")
        self.db.rpc.return_value.execute.return_value.data = {"ok": True, "changed": True, "status": "refunded"}
        with patch.object(bank, "bank_call", new_callable=AsyncMock) as request:
            request.return_value = proof(Status="PARTIAL_REFUNDED", Amount=4473)
            with self.assertRaises(RuntimeError):
                await bank.reconcile(order)
            self.db.rpc.assert_not_called()
            request.return_value = proof(Status="REFUNDED", Amount=0)
            result = await bank.reconcile(order)
        self.assertEqual(result["status"], "refunded")
        name, arguments = self.db.rpc.call_args.args
        self.assertEqual(name, "nabex_apply_nbp_tbank_pack")
        self.assertEqual(arguments["p_amount_kopecks"], 4970)
        self.assertIs(arguments["p_refunded"], True)
        self.partner.assert_not_called()

    async def test_late_nano_banana_confirmation_keeps_refunded_status(self):
        self.lookup.return_value = dict(ORDER, nbp_1k_pack=True, amount_kopecks=4970, tokens=0, state="applied")
        self.db.rpc.return_value.execute.return_value.data = {"ok": True, "changed": False, "status": "refunded"}
        with patch.object(bank, "bank_call", new_callable=AsyncMock, return_value=proof(Amount=4970)):
            result = await bank.buyer_status("tb-" + OID, 42)
        self.assertEqual(result, {"ok": True, "payment_id": "tb-" + OID, "status": "refunded"})
        self.assertIs(self.db.rpc.call_args.args[1]["p_refunded"], False)

    async def test_nano_banana_refund_before_credit_is_recorded_once(self):
        order = dict(ORDER, nbp_1k_pack=True, amount_kopecks=4970, tokens=0)
        self.db.rpc.return_value.execute.return_value.data = {"ok": True, "changed": True, "status": "refunded"}
        with patch.object(bank, "bank_call", new_callable=AsyncMock, return_value=proof(Status="REFUNDED", Amount=0)) as request:
            self.assertEqual((await bank.reconcile(order))["status"], "refunded")
            self.assertIs(self.db.rpc.call_args.args[1]["p_refunded"], True)
            saved = dict(order, state="canceled", nbp_1k_refunded_at="2026-12-29T00:00:00Z")
            self.assertEqual((await bank.reconcile(saved, confirmed_notice=True))["status"], "refunded")
            request.assert_awaited_once()
        self.db.rpc.assert_called_once()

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
        bank.apply_topup_event.return_value = {"ok": True}
        DELIVER_PARTNER(ORDER)
        bank.apply_topup_event.assert_called_once_with(
            referred_user_id=42,
            source_payment_id="tb-" + OID,
            payment_amount_rub=100.0,
            purchased_tokens=10,
            payment_provider="tbank",
            meta={"payment_type": "topup"},
        )

    def test_subscription_does_not_create_partner_commission(self):
        bank.apply_topup_event.reset_mock()
        result = DELIVER_PARTNER(dict(ORDER, plan_code="spark"))
        self.assertEqual(result, {"ok": True, "skipped": "subscription"})
        bank.apply_topup_event.assert_not_called()

    def test_no_referral_is_a_successful_skipped_partner_event(self):
        bank.apply_topup_event.reset_mock()
        bank.apply_topup_event.return_value = {"ok": True, "skipped": True, "reason": "no_referral"}
        result = DELIVER_PARTNER(ORDER)
        self.assertEqual(result["reason"], "no_referral")

    def test_partner_delivery_failure_keeps_error_visible_for_outbox_retry(self):
        bank.apply_topup_event.reset_mock()
        bank.apply_topup_event.return_value = {"ok": False, "reason": "temporary_failure"}
        with self.assertRaisesRegex(RuntimeError, "partner commission delivery"):
            DELIVER_PARTNER(ORDER)
        bank.apply_topup_event.assert_called_once()

    async def test_paid_order_revalidates_provider_then_retries_partner_without_new_credit(self):
        with patch.object(bank, "bank_call", new=AsyncMock(return_value=proof())) as call:
            result = await bank.reconcile(dict(ORDER, state="applied"))
            self.assertEqual(result["status"], "applied")
            self.partner.assert_called_once()
            self.apply.assert_not_called()
            call.assert_awaited_once_with("GetState", {"PaymentId": ORDER["bank_payment_id"]})

    async def test_pending_order_with_partial_refund_is_canceled_for_review(self):
        partial = proof(Status="PARTIAL_REFUNDED", Amount=9000)
        with patch.object(bank, "bank_call", new=AsyncMock(return_value=partial)):
            with patch.object(bank, "cancel_pending") as canceled:
                result = await bank.reconcile(dict(ORDER, state="pending"))
        self.assertEqual(result["status"], "canceled")
        canceled.assert_called_once()
        self.apply.assert_not_called()
        self.partner.assert_not_called()

    async def test_paid_order_with_provider_refund_fails_closed_without_recredit(self):
        refunded = proof(Status="REFUNDED", Success=True)
        with patch.object(bank, "bank_call", new=AsyncMock(return_value=refunded)) as call:
            with self.assertRaisesRegex(RuntimeError, "требуется отдельная сверка возврата"):
                await bank.reconcile(dict(ORDER, state="applied"))
            self.partner.assert_not_called()
            self.apply.assert_not_called()
            call.assert_awaited_once_with("GetState", {"PaymentId": ORDER["bank_payment_id"]})

    async def test_failed_telegram_edit_preserves_retry_and_partner_processing(self):
        order = dict(ORDER, state="applied")
        self.confirm_message.side_effect = TimeoutError()
        with patch.object(bank, "bank_call", new=AsyncMock(return_value=proof())) as call:
            self.assertEqual((await bank.reconcile(order))["status"], "applied")
            self.partner.assert_called_once_with(order)
            self.finish.assert_not_called()
            self.confirm_message.side_effect = None
            await bank.reconcile(order)
            self.finish.assert_called_once_with(order)
            self.apply.assert_not_called()
            self.assertEqual(call.await_count, 2)

    def test_chat_return_opens_bot_without_start_command(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_USERNAME": "@NabexDemoBot"}):
            self.assertEqual(bank.telegram_return_page(chat=True), "https://t.me/NabexDemoBot")

if __name__ == "__main__":
    unittest.main()
