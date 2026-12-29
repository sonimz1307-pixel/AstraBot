import importlib.util
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
import httpx


class HappyWanStageConfirmationTest(unittest.IsolatedAsyncioTestCase):
    first = "11111111-1111-4111-8111-111111111111"
    second = "22222222-2222-4222-8222-222222222222"

    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, {"KLING45_PILOT_TELEGRAM_ID": "42"}))
        self.redis = SimpleNamespace(hgetall=AsyncMock())
        self.get_redis = AsyncMock(return_value=self.redis)
        self.enqueue = AsyncMock()
        dependencies = {
            "nano_pro_stage": SimpleNamespace(API="api", WORKER="worker", guard=lambda _: None),
            "queue_redis": SimpleNamespace(get_redis=self.get_redis, enqueue_reliable_job=self.enqueue,
                                           ack_reliable_job=None, dequeue_reliable_job=None,
                                           reliable_job_was_enqueued=None),
            "billing_db": SimpleNamespace(add_tokens=None, resolve_billing_user_id=None, supabase=None),
        }
        path = Path(__file__).resolve().parents[1] / "happywan_toapis_stage.py"
        spec = importlib.util.spec_from_file_location("happywan_stage_confirmation_test", path)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, dependencies):
            spec.loader.exec_module(module)
        app = FastAPI()
        module.routes(app, lambda request: {"telegram_user_id": 42})
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=module.BASE,
            headers={"Origin": module.BASE, "Content-Type": "application/json"},
        ))

    async def test_repeated_top_level_quote_id_is_rejected_before_queue_access(self):
        for case in ("success", "failure"):
            for duplicate_key in ("quote_id", r"\u0071uote_id"):
                for fields in ((("quote_id", self.first), (duplicate_key, self.second)),
                               ((duplicate_key, self.second), ("quote_id", self.first))):
                    with self.subTest(case=case, fields=fields):
                        raw_fields = ",".join(f'"{name}":"{value}"' for name, value in fields)
                        response = await self.client.post(f"/staging/happywan/run/{case}",
                                                          content="{" + raw_fields + "}")
                        self.assertEqual(response.status_code, 422)
                        self.assertEqual(response.json(), {"detail": "Поле quote_id должно быть указано один раз."})
        self.get_redis.assert_not_awaited()
        self.enqueue.assert_not_awaited()

    async def test_single_quote_id_preserves_completed_replay(self):
        for case, state in (("success", "delivered"), ("failure", "refunded")):
            with self.subTest(case=case):
                self.redis.hgetall.return_value = {"owner": "42", "case": case, "status": state}
                response = await self.client.post(f"/staging/happywan/run/{case}", json={"quote_id": self.first})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"id": self.first})
        self.enqueue.assert_not_awaited()
