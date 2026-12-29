import ast
import subprocess
import unittest
from pathlib import Path
from unittest.mock import MagicMock


class ReviewDashboard(unittest.TestCase):
    def setUp(self):
        tree = ast.parse(Path("app/services/partner_program.py").read_text())
        tree.body = [f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name in {
            "partner_token_summary", "get_partner_dashboard", "admin_mark_payout_paid", "admin_reject_payout",
            "admin_list_payouts", "admin_payout_columns"
        }]
        self.db = MagicMock()
        self.api = dict(PartnerProgramError=ValueError, partner_rewards_mode=lambda: "tokens",
                        _require_supabase=lambda: self.db, ensure_partner_profile=lambda uid: {},
                        _public_profile=lambda p: p, _count=lambda *args, **kwargs: 0)
        exec(compile("from __future__ import annotations\n" + ast.unparse(tree), "partner", "exec"), self.api)

    def test_dashboard_no_cash(self):
        d = self.api["get_partner_dashboard"](5)
        self.assertEqual((d["mode"], d["status"]), ("tokens", "review"))
        self.assertEqual(set(d["stats"]), {"total_referrals", "paid_referrals"})
        self.db.table.assert_called_once_with("partner_referrals")

    def test_ready_and_invalid(self):
        row = dict(status="ready", earned_tokens=21, credited_tokens=21, carry_tenths=5)
        result = self.db.rpc.return_value.execute.return_value
        result.data = row
        d = self.api["get_partner_dashboard"](5)
        self.assertEqual((d["status"], d["stats"]["credited_tokens"]), ("ready", 21))
        self.db.rpc.assert_called_once_with("nabex_partner_reward_summary",
                                            {"p_channel": "workspace", "p_identity": 5})
        for bad in ({"credited_tokens": True}, {"earned_tokens": 20}, {"carry_tenths": 10}):
            result.data = {**row, **bad}
            self.assertEqual(self.api["partner_token_summary"](self.db, "workspace", 5),
                             {"status": "review"})

    def test_admin_cannot_mutate(self):
        for action in ("admin_mark_payout_paid", "admin_reject_payout"):
            with self.assertRaisesRegex(ValueError, "только для просмотра"):
                self.api[action](payout_id="test")
        self.db.rpc.assert_not_called()

    def test_restricted_columns(self):
        for mode in ("tokens", "review", "invalid"):
            fields = self.api["admin_payout_columns"](mode)
            for excluded in ("*", "card", "comment", "note"):
                self.assertNotIn(excluded, fields)
        self.assertEqual(self.api["admin_payout_columns"]("rub"), "*")

    def test_partner_token_views(self):
        subprocess.run(["node", "tests/partner_token_views.mjs"], check=True, timeout=15)

    def test_rpc_failure_clears_previous_result_on_both_channels(self):
        execute = self.db.rpc.return_value.execute
        for channel in ("workspace", "telegram"):
            execute.side_effect = None
            execute.return_value.data = dict(status="ready", earned_tokens=21, credited_tokens=21, carry_tenths=5)
            lookup = self.api["partner_token_summary"]
            self.assertEqual(lookup(self.db, channel, 5)["status"], "ready")
            execute.side_effect = TimeoutError()
            self.assertEqual(lookup(self.db, channel, 5), {"status": "review"})
