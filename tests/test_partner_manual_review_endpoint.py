import ast
import asyncio
import os
import sys
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4


class HttpError(Exception):
    def __init__(self, status_code, detail):
        self.status_code, self.detail = status_code, detail


def load_handler(client):
    tree = ast.parse(Path("app/routers/partner_program_api.py").read_text(encoding="utf-8"))
    handler = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                   and node.name == "partner_record_refund_review")
    handler.decorator_list = []
    tree.body = [handler]
    scope = dict(os=os, datetime=datetime, timezone=timezone, Header=lambda default, **kw: default,
                 HTTPException=HttpError, supabase=client)
    exec(compile(tree, "partner_program_api.py", "exec",
                 flags=__import__("__future__").annotations.compiler_flag), scope)
    return scope["partner_record_refund_review"]


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_never_verifies_or_writes(self):
        client = Mock()
        verifier = Mock()
        auth = types.SimpleNamespace(_check_telegram_init_data=verifier, ADMIN_IDS={42})
        with patch.dict(sys.modules, {"app.routers.prompts_admin": auth}), \
                patch.dict(os.environ, {"PARTNER_MANUAL_REVIEW_ENABLED": "0"}):
            with self.assertRaises(HttpError) as err:
                await load_handler(client)(uuid4(), types.SimpleNamespace(), "signed")
            self.assertEqual(err.exception.status_code, 404)
            verifier.assert_not_called()
            client.rpc.assert_not_called()

    async def test_unlisted_identity_never_writes(self):
        import time
        client = Mock()
        auth = types.SimpleNamespace(ADMIN_IDS={42}, _check_telegram_init_data=lambda _: {
            "user": {"id": 99}, "data": {"auth_date": str(int(time.time()))}})
        with patch.dict(sys.modules, {"app.routers.prompts_admin": auth}), \
                patch.dict(os.environ, {"PARTNER_MANUAL_REVIEW_ENABLED": "1"}):
            with self.assertRaises(HttpError) as err:
                await load_handler(client)(uuid4(), types.SimpleNamespace(), "signed")
            self.assertEqual(err.exception.status_code, 403)
            client.rpc.assert_not_called()

    async def test_verified_identity_is_used_for_receipt(self):
        import time
        request_id, event_id = uuid4(), uuid4()
        client = Mock()
        client.rpc.return_value.execute.return_value = types.SimpleNamespace(data=str(request_id))
        auth = types.SimpleNamespace(ADMIN_IDS={42}, _check_telegram_init_data=lambda _: {
            "user": {"id": 42}, "data": {"auth_date": str(int(time.time()))}})
        payload = types.SimpleNamespace(request_id=request_id, decision="escalate",
                                        evidence_reference="case-1")
        with patch.dict(sys.modules, {"app.routers.prompts_admin": auth}), \
                patch.dict(os.environ, {"PARTNER_MANUAL_REVIEW_ENABLED": "1"}):
            result = await load_handler(client)(event_id, payload, "signed")
        self.assertEqual(result["request_id"], str(request_id))
        self.assertEqual(client.rpc.call_args.args[1]["p_reviewer_id"], 42)
