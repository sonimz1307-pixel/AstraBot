import unittest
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
        db.rpc.return_value.execute.assert_called_once()


if __name__ == "__main__":
    unittest.main()
