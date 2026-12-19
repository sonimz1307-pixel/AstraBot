from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from app.services import partner_program as partner


class PartnerProgramTests(unittest.TestCase):
    def test_normalize_ref_code_accepts_bot_prefix(self):
        self.assertEqual(partner.normalize_ref_code("ref_nabABC123"), "NABABC123")

    def test_bind_referral_rejects_self_referral(self):
        sb = MagicMock()
        profile = {"user_id": 41, "ref_code": "NAB41XYZ", "status": "active"}
        with patch.object(partner, "_require_supabase", return_value=sb), patch.object(
            partner, "_select_one", return_value=profile
        ):
            result = partner.bind_referral(referred_user_id=41, ref_code="NAB41XYZ")
        self.assertFalse(result["bound"])
        self.assertEqual(result["reason"], "self_referral")
        sb.table.assert_not_called()

    def test_existing_referral_cannot_be_reassigned(self):
        sb = MagicMock()
        profile = {"user_id": 41, "ref_code": "NAB41XYZ", "status": "active"}
        existing = {"partner_user_id": 77, "referred_user_id": 99}
        with patch.object(partner, "_require_supabase", return_value=sb), patch.object(
            partner, "_select_one", side_effect=[profile, existing]
        ):
            result = partner.bind_referral(referred_user_id=99, ref_code="NAB41XYZ")
        self.assertTrue(result["already_exists"])
        self.assertFalse(result["bound"])
        self.assertEqual(result["partner_user_id"], 77)
        sb.table.assert_not_called()

    def test_insert_race_does_not_claim_another_partners_referral(self):
        sb = MagicMock()
        sb.table.return_value.insert.return_value.execute.side_effect = RuntimeError("duplicate referral")
        profile = {"user_id": 41, "ref_code": "NAB41XYZ", "status": "active"}
        existing = {"partner_user_id": 77, "referred_user_id": 99}
        with patch.object(partner, "_require_supabase", return_value=sb), patch.object(
            partner, "_select_one", side_effect=[profile, None, existing]
        ):
            result = partner.bind_referral(referred_user_id=99, ref_code="NAB41XYZ")
        self.assertTrue(result["already_exists"])
        self.assertFalse(result["bound"])
        self.assertEqual(result["partner_user_id"], 77)

    def test_new_referral_is_bound_to_active_partner(self):
        sb = MagicMock()
        inserted = {"id": "ref-1", "partner_user_id": 41, "referred_user_id": 99}
        sb.table.return_value.insert.return_value.execute.return_value = SimpleNamespace(data=[inserted])
        profile = {"user_id": 41, "ref_code": "NAB41XYZ", "status": "active"}
        with patch.object(partner, "_require_supabase", return_value=sb), patch.object(
            partner, "_select_one", side_effect=[profile, None]
        ):
            result = partner.bind_referral(
                referred_user_id=99, ref_code="NAB41XYZ", source="site"
            )
        self.assertTrue(result["bound"])
        self.assertEqual(result["partner_user_id"], 41)
        payload = sb.table.return_value.insert.call_args.args[0]
        self.assertEqual(payload["referred_user_id"], 99)
        self.assertEqual(payload["partner_user_id"], 41)
        self.assertEqual(payload["source"], "site")

    def test_topup_event_passes_stable_payment_identity_to_rpc(self):
        sb = MagicMock()
        sb.rpc.return_value.execute.return_value = SimpleNamespace(
            data={"ok": True, "commission_amount_rub": 300}
        )
        with patch.object(partner, "_require_supabase", return_value=sb):
            result = partner.apply_topup_event(
                referred_user_id=99,
                source_payment_id="payment-unique-001",
                payment_amount_rub=1000,
                purchased_tokens=100,
                payment_provider="yookassa",
                meta={"event": "payment.succeeded"},
            )
        self.assertTrue(result["ok"])
        sb.rpc.assert_called_once_with(
            "partner_apply_topup_commission_guarded",
            {
                "p_referred_user_id": 99,
                "p_source_payment_id": "payment-unique-001",
                "p_payment_amount_rub": 1000.0,
                "p_purchased_tokens": 100,
                "p_payment_provider": "yookassa",
                "p_meta": {"event": "payment.succeeded"},
            },
        )

    def test_topup_retry_reuses_payment_identity_for_rpc_idempotency(self):
        sb = MagicMock()
        sb.rpc.return_value.execute.side_effect = [
            SimpleNamespace(data={"ok": True, "commission_id": "commission-001"}),
            SimpleNamespace(data={"ok": True, "duplicate": True, "commission_id": "commission-001"}),
        ]
        payment_id = "payment-retry-stable-001"
        results = []
        with patch.object(partner, "_require_supabase", return_value=sb):
            for _ in range(2):
                results.append(partner.apply_topup_event(
                    referred_user_id=99,
                    source_payment_id=payment_id,
                    payment_amount_rub=1250,
                    purchased_tokens=125,
                    payment_provider="yookassa",
                ))

        self.assertEqual(sb.rpc.call_count, 2)
        self.assertEqual(sb.rpc.call_args_list[0].args[0], "partner_apply_topup_commission_guarded")
        self.assertTrue(results[1]["duplicate"])
        rpc_params = [call.args[1] for call in sb.rpc.call_args_list]
        self.assertEqual(
            [params["p_source_payment_id"] for params in rpc_params],
            [payment_id, payment_id],
        )
        self.assertEqual(
            [params["p_payment_amount_rub"] for params in rpc_params],
            [1250.0, 1250.0],
        )

    def test_invalid_topup_does_not_call_commission_rpc(self):
        sb = MagicMock()
        with patch.object(partner, "_require_supabase", return_value=sb):
            result = partner.apply_topup_event(
                referred_user_id=99,
                source_payment_id="payment-unique-002",
                payment_amount_rub=0,
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "bad_payment_amount")
        sb.rpc.assert_not_called()

    def test_website_partner_dashboard_uses_shared_readonly_aggregation(self):
        expected = {"ok": True, "stats": {"total_referrals": 3}, "referrals": [], "commissions": [], "payouts": []}
        with patch.object(partner, "ensure_partner_profile") as ensure_profile, patch.object(
            partner, "get_partner_dashboard_readonly", return_value=expected
        ) as read_dashboard:
            result = partner.get_partner_dashboard(41)

        ensure_profile.assert_called_once_with(41)
        read_dashboard.assert_called_once_with(41)
        self.assertIs(result, expected)

    def test_partner_dashboard_labels_do_not_expose_referred_user_ids(self):
        sb = MagicMock()
        sb.table.return_value.select.return_value.eq.return_value.not_.is_.return_value.execute.return_value = SimpleNamespace(count=1, data=[])
        sb.table.return_value.select.return_value.eq.return_value.order.return_value.limit.return_value.execute.side_effect = [
            SimpleNamespace(data=[
                {"id": "r1", "referred_user_id": 123456789, "source": "site", "created_at": "2026-12-01", "first_paid_at": None},
                {"id": "r2", "referred_user_id": 987654321, "source": "telegram", "created_at": "2026-12-02", "first_paid_at": "2026-12-03"},
            ]),
            SimpleNamespace(data=[
                {"id": "c1", "referred_user_id": 987654321, "payment_provider": "tbank", "payment_amount_rub": 1000, "commission_percent": 10, "commission_amount_rub": 100, "created_at": "2026-12-03"},
            ]),
            SimpleNamespace(data=[]),
        ]
        profile = {"user_id": 41, "ref_code": "NAB41XYZ", "status": "active"}
        balance = {"earned_total_rub": 100, "available_balance_rub": 100}
        with patch.object(partner, "_require_supabase", return_value=sb), patch.object(
            partner, "_select_one", side_effect=[profile, balance]
        ), patch.object(partner, "_count", return_value=2):
            result = partner.get_partner_dashboard_readonly(41)

        self.assertEqual([row["label"] for row in result["referrals"]], ["Реферал №1", "Реферал №2"])
        self.assertEqual(result["commissions"][0]["referral_label"], "Реферал №2")
        serialized = str(result)
        self.assertNotIn("123456789", serialized)
        self.assertNotIn("987654321", serialized)

    def test_readonly_partner_dashboard_never_creates_profile_or_balance(self):
        sb = MagicMock()
        sb.table.return_value.select.return_value.eq.return_value.not_.is_.return_value.execute.return_value = SimpleNamespace(count=2, data=[])
        sb.table.return_value.select.return_value.eq.return_value.order.return_value.limit.return_value.execute.side_effect = [
            SimpleNamespace(data=[]),  # referrals
            SimpleNamespace(data=[]),  # commissions
            SimpleNamespace(data=[]),  # payouts
        ]
        profile = {"user_id": 41, "ref_code": "NAB41XYZ", "status": "active"}
        balance = {
            "earned_total_rub": 1250,
            "available_balance_rub": 900,
            "pending_payout_balance_rub": 100,
            "paid_total_rub": 250,
        }
        with patch.object(partner, "_require_supabase", return_value=sb), patch.object(
            partner, "_select_one", side_effect=[profile, balance]
        ), patch.object(partner, "_count", return_value=12):
            result = partner.get_partner_dashboard_readonly(41)

        self.assertEqual(result["stats"]["total_referrals"], 12)
        self.assertEqual(result["stats"]["paid_referrals"], 2)
        self.assertEqual(result["stats"]["earned_total_rub"], 1250.0)
        sb.table.return_value.insert.assert_not_called()
        sb.table.return_value.update.assert_not_called()
        sb.table.return_value.delete.assert_not_called()
        sb.rpc.assert_not_called()

    def test_readonly_partner_dashboard_does_not_create_missing_profile_or_balance(self):
        sb = MagicMock()
        sb.table.return_value.select.return_value.eq.return_value.not_.is_.return_value.execute.return_value = SimpleNamespace(count=0, data=[])
        sb.table.return_value.select.return_value.eq.return_value.order.return_value.limit.return_value.execute.side_effect = [
            SimpleNamespace(data=[]),
            SimpleNamespace(data=[]),
            SimpleNamespace(data=[]),
        ]
        with patch.object(partner, "_require_supabase", return_value=sb), patch.object(
            partner, "_select_one", side_effect=[None, None]
        ), patch.object(partner, "_count", return_value=0):
            result = partner.get_partner_dashboard_readonly(41)

        self.assertEqual(result["profile"]["status"], "inactive")
        self.assertEqual(result["stats"]["available_balance_rub"], 0.0)
        sb.table.return_value.insert.assert_not_called()
        sb.rpc.assert_not_called()

    def test_payout_uses_idempotent_rpc_and_masks_card_for_partner(self):
        sb = MagicMock()
        sb.rpc.return_value.execute.return_value = SimpleNamespace(
            data={"payout_id": "00000000-0000-0000-0000-000000000123", "created": False}
        )
        payout_row = {
            "id": "00000000-0000-0000-0000-000000000123",
            "partner_user_id": 41,
            "amount_rub": 1500,
            "card_number": "4111111111111111",
            "card_last4": "1111",
            "card_holder_name": "Test Partner",
            "status": "pending",
        }
        with patch.object(partner, "_require_supabase", return_value=sb), patch.object(
            partner, "_select_one", return_value=payout_row
        ):
            result = partner.create_partner_payout(
                partner_user_id=41,
                amount_rub=1500,
                card_number="4111111111111111",
                card_holder_name="Test Partner",
                idempotency_key="webpayout_0123456789abcdef",
            )
        self.assertTrue(result["idempotent_replay"])
        self.assertFalse(result["created"])
        self.assertEqual(
            sb.rpc.call_args.args[0], "partner_create_payout_idempotent"
        )
        self.assertEqual(
            sb.rpc.call_args.args[1]["p_idempotency_key"],
            "webpayout_0123456789abcdef",
        )
        self.assertEqual(result["payout"]["card_mask"], "4111 **** **** 1111")
        self.assertNotIn("card_number", result["payout"])

    def test_payout_rejects_invalid_idempotency_key_before_rpc(self):
        sb = MagicMock()
        with patch.object(partner, "_require_supabase", return_value=sb):
            with self.assertRaises(partner.PartnerProgramError):
                partner.create_partner_payout(
                    partner_user_id=41,
                    amount_rub=1500,
                    card_number="4111111111111111",
                    card_holder_name="Test Partner",
                    idempotency_key="short",
                )
        sb.rpc.assert_not_called()

    def test_payout_minimum_is_enforced_before_rpc(self):
        sb = MagicMock()
        with patch.object(partner, "_require_supabase", return_value=sb):
            with self.assertRaises(partner.PartnerProgramError):
                partner.create_partner_payout(
                    partner_user_id=41,
                    amount_rub=999,
                    card_number="4111111111111111",
                    card_holder_name="Test Partner",
                )
        sb.rpc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
