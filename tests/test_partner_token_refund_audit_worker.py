import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)


class PartnerTokenRefundAuditWorkerTests(unittest.TestCase):
    def test_existing_chat_worker_runs_guarded_refund_audit_loop(self):
        main = next(node for node in TREE.body
                    if isinstance(node, ast.AsyncFunctionDef) and node.name == "main")
        calls = [node for node in ast.walk(main)
                 if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name)
                 and node.func.id == "_partner_token_refund_audit_loop"]
        self.assertEqual(len(calls), 1)

    def test_audit_is_explicitly_opt_in_and_distributed_lock_protected(self):
        audit = next(node for node in TREE.body
                     if isinstance(node, ast.AsyncFunctionDef)
                     and node.name == "_run_partner_token_refund_audit_once")
        source = ast.get_source_segment(SOURCE, audit)
        self.assertIn("PARTNER_TOKEN_REFUND_AUDIT_ENABLED", source)
        self.assertIn("PARTNER_REWARDS_MODE", source)
        self.assertIn('_redis_lock("partner-token-refund-audit")', source)
        self.assertIn("_assert_chat_lock_owned(lease)", source)
        self.assertIn("refresh_due_partner_token_evidence", source)

    def test_refresh_loop_keeps_evidence_inside_freshness_window(self):
        loop = next(node for node in TREE.body
                    if isinstance(node, ast.AsyncFunctionDef)
                    and node.name == "_partner_token_refund_audit_loop")
        source = ast.get_source_segment(SOURCE, loop)
        self.assertIn('"PARTNER_TOKEN_REFUND_AUDIT_INTERVAL_SEC", "120"', source)
        self.assertIn("max(30, min(interval, 300))", source)


if __name__ == "__main__":
    unittest.main()
