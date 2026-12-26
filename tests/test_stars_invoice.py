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
