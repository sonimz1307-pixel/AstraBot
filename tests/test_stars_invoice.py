"""Offline checks for Stars quotes across a tariff change."""
import ast
import hashlib
import hmac
import unittest
from pathlib import Path
from typing import Any, Dict, Optional


class StarsInvoiceTests(unittest.TestCase):
    def test_quote_keeps_price_and_rejects_tampering(self):
        source = Path(__file__).resolve().parents[1] / "main.py"
        names = {"_find_pack_by_tokens", "_stars_invoice_signature",
                 "_stars_invoice_payload", "_stars_payment_pack"}
        nodes = [
            node for node in ast.parse(source.read_text(encoding="utf-8")).body
            if getattr(node, "name", None) in names
            or isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id in {"TOPUP_PACKS", "_LEGACY_STARS_PRICES"}
                for target in node.targets
            )
        ]
        scope = dict(globals(), TELEGRAM_BOT_TOKEN="offline-test")
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), scope)
        make = scope["_stars_invoice_payload"]
        validate = scope["_stars_payment_pack"]
        current = scope["_find_pack_by_tokens"](20)
        self.assertEqual(current["stars"], 200)
        quote = make(dict(current, stars=110), 123)
        self.assertEqual(validate(quote, 123, "XTR", 110, settled=True), current)
        self.assertIsNone(validate(quote, 123, "XTR", 200, settled=True))
        self.assertIsNone(validate(quote.replace(":110:", ":200:"), 123, "XTR", 200))
        self.assertIsNone(validate(quote, 124, "XTR", 110))
        self.assertEqual(validate("stars_topup:20:123", 123, "XTR", 110, settled=True), current)
        self.assertIsNone(validate("stars_topup:20:123", 123, "XTR", 110))

    def test_refund_uses_historic_credit_and_stable_debit_id(self):
        from uuid import NAMESPACE_URL, uuid5

        source = Path(__file__).resolve().parents[1] / "main.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        update = next(node for node in tree.body
                      if getattr(node, "name", None) == "_process_telegram_update_impl")
        start = next(i for i, node in enumerate(update.body) if isinstance(node, ast.Assign)
                     and any(isinstance(target, ast.Name) and target.id == "refund"
                             for target in node.targets))
        handler = ast.parse("def refund_update(message, user_id): pass").body[0]
        handler.body = update.body[start:start + 2]
        ledger_ref = next(node for node in tree.body
                          if getattr(node, "name", None) == "_payment_ledger_ref")
        calls = []
        payload = "stars_topup:20:123"
        historic_id = "historical-ledger-id"

        def lookup(actual_payload, charge_id):
            self.assertEqual((actual_payload, charge_id), (payload, "historic-charge"))
            return dict(id=historic_id, telegram_user_id=123, delta_tokens=20)

        class HTTPException(Exception):
            def __init__(self, *, status_code, detail):
                super().__init__(detail)
                self.status_code = status_code

        self.assertTrue(any(
            isinstance(node, ast.ImportFrom) and node.module == "fastapi"
            and any(alias.name == "HTTPException" and alias.asname is None for alias in node.names)
            for node in tree.body
        ))
        scope = dict(
            uuid5=uuid5, NAMESPACE_URL=NAMESPACE_URL,
            HTTPException=HTTPException,
            get_stars_topup=lambda ref: None, get_legacy_stars_topup=lookup,
            _stars_payment_pack=lambda *args, **kwargs: {"tokens": 20},
            resolve_billing_user_id=int,
            add_tokens=lambda user, delta, **kwargs: calls.append((user, delta, kwargs)),
        )
        module = ast.fix_missing_locations(ast.Module(body=[ledger_ref, handler], type_ignores=[]))
        exec(compile(module, str(source), "exec"), scope)
        message = {"refunded_payment": dict(invoice_payload=payload, total_amount=110,
                                            currency="XTR", telegram_payment_charge_id="historic-charge")}
        for _ in range(2):
            self.assertEqual(scope["refund_update"](message, 123), {"ok": True})
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        user, delta, ledger = calls[0]
        self.assertEqual((user, delta), (123, -20))
        self.assertEqual(ledger["ledger_id"], ledger["ref_id"])
        self.assertEqual(ledger["meta"]["purchase_ref"], historic_id)

        scope["get_legacy_stars_topup"] = lambda *_: None
        with self.assertRaises(HTTPException) as error:
            scope["refund_update"](message, 123)
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(len(calls), 2)
