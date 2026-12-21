import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.services.partner_program import partner_token_summary


class PartnerTokenSummaryContractTests(unittest.TestCase):
    def test_workspace_summary_returns_only_validated_integer_fields(self):
        db = MagicMock()
        db.rpc.return_value.execute.return_value = SimpleNamespace(data={
            "status": "ready",
            "earned_tokens": 12,
            "credited_tokens": 12,
            "carry_tenths": 7,
        })

        result = partner_token_summary(db, "workspace", 42)

        self.assertEqual(result, {
            "status": "ready",
            "earned_tokens": 12,
            "credited_tokens": 12,
            "carry_tenths": 7,
        })
        db.rpc.assert_called_once_with(
            "nabex_partner_reward_summary",
            {"p_channel": "workspace", "p_identity": 42},
        )

    def test_telegram_summary_uses_same_rpc_contract_with_telegram_identity(self):
        db = MagicMock()
        db.rpc.return_value.execute.return_value = SimpleNamespace(data={
            "status": "ready",
            "earned_tokens": 5,
            "credited_tokens": 5,
            "carry_tenths": 0,
        })

        result = partner_token_summary(db, "telegram", 9001)

        self.assertEqual(result["status"], "ready")
        db.rpc.assert_called_once_with(
            "nabex_partner_reward_summary",
            {"p_channel": "telegram", "p_identity": 9001},
        )

    def test_pending_or_unavailable_summary_fails_closed(self):
        for data in (None, {}, {"status": "review"}):
            with self.subTest(data=data):
                db = MagicMock()
                db.rpc.return_value.execute.return_value = SimpleNamespace(data=data)
                self.assertEqual(partner_token_summary(db, "workspace", 42), {"status": "review"})

    def test_malformed_numeric_fields_fail_closed_including_booleans(self):
        invalid_rows = (
            {"earned_tokens": True, "credited_tokens": True, "carry_tenths": 0},
            {"earned_tokens": 4, "credited_tokens": 3, "carry_tenths": 1},
            {"earned_tokens": -1, "credited_tokens": -1, "carry_tenths": 0},
            {"earned_tokens": 1, "credited_tokens": 1, "carry_tenths": 10},
            {"earned_tokens": 1.0, "credited_tokens": 1, "carry_tenths": 0},
        )
        for values in invalid_rows:
            with self.subTest(values=values):
                db = MagicMock()
                db.rpc.return_value.execute.return_value = SimpleNamespace(data={
                    "status": "ready", **values,
                })
                self.assertEqual(partner_token_summary(db, "workspace", 42), {"status": "review"})

    def test_invalid_channel_or_identity_never_calls_database(self):
        for channel, identity in (("telegram", True), ("workspace", 0), ("other", 42)):
            with self.subTest(channel=channel, identity=identity):
                db = MagicMock()
                self.assertEqual(partner_token_summary(db, channel, identity), {"status": "review"})
                db.rpc.assert_not_called()

    def test_database_error_fails_closed(self):
        db = MagicMock()
        db.rpc.side_effect = RuntimeError("unavailable")
        self.assertEqual(partner_token_summary(db, "telegram", 9001), {"status": "review"})


if __name__ == "__main__":
    unittest.main()
