"""Read-only workspace payment status and explicit reconciliation route checks."""
import ast
import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

# Keep this suite offline and independent of optional production integrations.
billing_db_stub = types.ModuleType("billing_db")
billing_db_stub.resolve_billing_user_id = lambda user_id: int(user_id or 0)
accounts_stub = types.ModuleType("yookassa_accounts")
accounts_stub.intent_account = lambda intent: str((intent.get("metadata") or {}).get("yookassa_account") or "legacy")
flow_stub = types.ModuleType("yookassa_flow")

async def _unused_provider_fetch(*args, **kwargs):
    raise AssertionError("Provider network access must be mocked in this test")

flow_stub.fetch_yookassa_payment = _unused_provider_fetch
store_stub = types.ModuleType("yookassa_store")
store_stub.get_yookassa_payment_intent = lambda payment_id: None

with patch.dict(sys.modules, {
    "billing_db": billing_db_stub,
    "yookassa_accounts": accounts_stub,
    "yookassa_flow": flow_stub,
    "yookassa_store": store_stub,
}):
    import workspace_payment_status as status_service


class WorkspacePaymentStatusTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.intent = {
            "payment_id": "payment-1",
            "user_id": 42,
            "tokens": 10,
            "amount_rub": 100,
            "payment_type": "topup",
            "plan_code": "",
            "state": "pending",
            "provider_status": "pending",
            "metadata": {"yookassa_account": "legacy"},
        }
        self.provider = {
            "id": "payment-1",
            "status": "pending",
            "paid": False,
            "amount": {"value": "100.00", "currency": "RUB"},
            "metadata": {"user_id": 42, "tokens": 10},
        }

    async def test_read_status_does_not_reconcile_or_mutate_intent(self):
        with patch.object(status_service, "get_yookassa_payment_intent", return_value=self.intent), \
             patch.object(status_service, "fetch_yookassa_payment", return_value=self.provider) as fetch:
            result = await status_service.read_workspace_payment_status("payment-1", expected_user_id=42)
        self.assertEqual(result["status"], "pending")
        self.assertFalse(result["paid"])
        fetch.assert_awaited_once_with("payment-1", account="legacy")

    async def test_other_users_payment_is_rejected_before_provider_request(self):
        with patch.object(status_service, "get_yookassa_payment_intent", return_value=self.intent), \
             patch.object(status_service, "fetch_yookassa_payment") as fetch:
            with self.assertRaises(PermissionError):
                await status_service.read_workspace_payment_status("payment-1", expected_user_id=99)
        fetch.assert_not_awaited()

    async def test_missing_intent_is_not_recovered_by_read_endpoint(self):
        with patch.object(status_service, "get_yookassa_payment_intent", return_value=None), \
             patch.object(status_service, "fetch_yookassa_payment") as fetch:
            with self.assertRaises(LookupError):
                await status_service.read_workspace_payment_status("unknown", expected_user_id=42)
        fetch.assert_not_awaited()

    async def test_applied_intent_returns_without_provider_or_financial_write(self):
        applied = {**self.intent, "state": "applied", "provider_status": "succeeded"}
        with patch.object(status_service, "get_yookassa_payment_intent", return_value=applied), \
             patch.object(status_service, "fetch_yookassa_payment") as fetch:
            result = await status_service.read_workspace_payment_status("payment-1", expected_user_id=42)
        self.assertEqual(result["status"], "applied")
        fetch.assert_not_awaited()

    async def test_provider_amount_mismatch_fails_closed(self):
        bad = {**self.provider, "amount": {"value": "99.00", "currency": "RUB"}}
        with patch.object(status_service, "get_yookassa_payment_intent", return_value=self.intent), \
             patch.object(status_service, "fetch_yookassa_payment", return_value=bad):
            with self.assertRaisesRegex(RuntimeError, "amount mismatch"):
                await status_service.read_workspace_payment_status("payment-1", expected_user_id=42)

    async def test_api_routes_separate_read_and_reconcile_methods(self):
        root = Path(__file__).resolve().parents[1]
        tree = ast.parse((root / "app/routers/web_workspace_api.py").read_text(encoding="utf-8"))
        routes = {}
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            methods = []
            paths = []
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute):
                    if decorator.func.attr in {"get", "post"} and decorator.args and isinstance(decorator.args[0], ast.Constant):
                        methods.append(decorator.func.attr.upper())
                        paths.append(decorator.args[0].value)
            if paths:
                routes[node.name] = (methods, paths, node)
        read = routes["workspace_yookassa_payment_status"]
        self.assertEqual(read[0], ["GET"])
        self.assertIn("/payment/status/{payment_id}", read[1])
        read_calls = {n.func.id for n in ast.walk(read[2]) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        self.assertNotIn("reconcile_yookassa_payment", read_calls)
        self.assertNotIn("apply_topup_event", read_calls)
        self.assertNotIn("get_balance", read_calls)

        write = routes["workspace_yookassa_payment_reconcile"]
        self.assertEqual(write[0], ["POST"])
        self.assertIn("/payment/reconcile/{payment_id}", write[1])
        self.assertTrue(any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "reconcile_yookassa_payment" for n in ast.walk(write[2])))


    async def test_topup_route_validates_and_forwards_idempotency_key(self):
        root = Path(__file__).resolve().parents[1]
        tree = ast.parse((root / "app/routers/web_workspace_api.py").read_text(encoding="utf-8"))
        nodes = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "workspace_topup_create"]
        self.assertEqual(len(nodes), 1)
        route = nodes[0]
        source = ast.unparse(route)
        self.assertIn("payload.idempotence_key", source)
        self.assertIn("idempotence_key=idempotence_key", source)
        self.assertIn("uuid4()", source)
        self.assertIn("fullmatch", source)
        payloads = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "WorkspaceTopupCreatePayload"]
        self.assertEqual(len(payloads), 1)
        payload_source = ast.unparse(payloads[0])
        self.assertIn("idempotence_key", payload_source)


if __name__ == "__main__":
    unittest.main()
