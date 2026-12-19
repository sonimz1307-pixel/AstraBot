"""Offline tests for the T-Bank notification HTTP acknowledgement boundary.

Extracts the route function without importing the full workspace API or making
network/database calls. Verifies that unprocessed bank events receive HTTP 503.
"""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock


ROOT = Path(__file__).resolve().parents[1]


class FakeResponse:
    def __init__(self, content=None, media_type=None, status_code=200):
        self.content = content
        self.media_type = media_type
        self.status_code = status_code


def load_route(handle_notice):
    source = (ROOT / "app/routers/web_workspace_api.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    node = next(
        item for item in tree.body
        if isinstance(item, ast.AsyncFunctionDef)
        and item.name == "workspace_tbank_notification"
    )
    node.decorator_list = []
    module = ast.Module(body=[node], type_ignores=[])
    env = {
        "Request": object,
        "Response": FakeResponse,
        "tbank_payments": SimpleNamespace(handle_notice=handle_notice),
    }
    exec(compile(module, "web_workspace_api.py", "exec"), env)
    return env["workspace_tbank_notification"]


class TBankWebhookRouteTests(TestCase):
    def run_route(self, handle_notice, body):
        route = load_route(handle_notice)
        request = SimpleNamespace(json=AsyncMock(return_value=body))
        return asyncio.run(route(request))

    def test_refund_processing_failure_returns_retryable_503(self):
        handle_notice = AsyncMock(side_effect=RuntimeError("refund reconciliation pending"))
        response = self.run_route(handle_notice, {"Status": "REFUNDED"})
        self.assertEqual(response.status_code, 503)
        handle_notice.assert_awaited_once_with({"Status": "REFUNDED"})

    def test_invalid_signature_remains_403(self):
        handle_notice = AsyncMock(side_effect=PermissionError("invalid signature"))
        response = self.run_route(handle_notice, {"Status": "CONFIRMED"})
        self.assertEqual(response.status_code, 403)

    def test_malformed_payload_remains_400(self):
        handle_notice = AsyncMock()
        response = self.run_route(handle_notice, [])
        self.assertEqual(response.status_code, 400)
        handle_notice.assert_not_awaited()

    def test_successful_notification_returns_ok(self):
        handle_notice = AsyncMock(return_value=None)
        response = self.run_route(handle_notice, {"Status": "CONFIRMED"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, "OK")


if __name__ == "__main__":
    import unittest
    unittest.main()
