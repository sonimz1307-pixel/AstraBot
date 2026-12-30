import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

import happywan_confirmation_staging as stage
import queue_redis
from app.services import workspace_auth


class HappyWanConfirmationStagingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, {"KLING45_PILOT_TELEGRAM_ID": "42"}))
        self.enterContext(patch.object(stage, "require_staging"))
        self.enterContext(patch.object(workspace_auth, "WORKSPACE_AUTH_SECRET", "happywan-fixture-test-secret"))
        self.queue = f"happywan-confirmation-ci-{uuid4().hex}"
        self.enterContext(patch.object(stage, "CONFIRMED_QUEUE", self.queue))
        self.refs = []
        self.rows = {}
        self.enterContext(patch.object(stage, "ledger", lambda ref: list(self.rows.get(ref, {}).values())))
        self.enterContext(patch.dict(sys.modules, {"billing_db": SimpleNamespace(add_tokens=self.add_tokens)}))
        if os.getenv("REDIS_URL"):
            self.assertIn(urlsplit(os.environ["REDIS_URL"]).hostname, {"127.0.0.1", "localhost", "::1"})
            self.redis = await queue_redis.get_redis(self.queue)
            self.take_job = self.take_redis_job
        else:
            try:
                from fakeredis.aioredis import FakeRedis
            except ImportError:
                self.skipTest("The confirmation acceptance test needs isolated Redis or fakeredis")
            self.redis = FakeRedis(decode_responses=True)
            self.addAsyncCleanup(self.redis.aclose)
            self.jobs = {}
            self.enterContext(patch.object(stage, "get_redis", AsyncMock(return_value=self.redis)))
            self.enterContext(patch.object(stage, "enqueue_reliable_job", side_effect=self.enqueue_local))
            self.take_job = self.take_local_job

        self.stream = queue_redis._reliable_stream_key(self.queue)
        self.addAsyncCleanup(self.delete_fixtures)
        token = workspace_auth.create_access_token(user={"id": 42}, ttl_seconds=300)
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=stage.create_app()),
            base_url=stage.BASE,
            headers={"Origin": stage.BASE, "Authorization": f"Bearer {token}"},
        ))

    def add_tokens(self, uid, delta, *, ledger_id, ref_id, reason, meta):
        self.assertEqual(uid, 42)
        self.assertEqual(meta, {"staging_fixture": True})
        self.rows.setdefault(ref_id, {}).setdefault(
            ledger_id, {"id": ledger_id, "reason": reason, "delta_tokens": delta}
        )

    async def delete_fixtures(self):
        keys = [self.stream]
        for ref in self.refs:
            keys.extend([
                stage.ui_state(ref), stage.ui_state(ref) + ":video",
                queue_redis._reliable_dedupe_key(self.queue, ref),
                queue_redis._reliable_state_key(self.queue, ref),
            ])
        await self.redis.delete(*keys)
        if os.getenv("REDIS_URL"):
            await queue_redis._reset_redis_client()

    async def enqueue_local(self, job, *, queue_name, dedupe_ttl_sec):
        self.assertEqual(queue_name, self.queue)
        self.jobs.setdefault(job["job_id"], job)

    async def take_local_job(self, ref):
        return self.jobs.pop(ref)

    async def take_redis_job(self, ref):
        job = await queue_redis.dequeue_reliable_job(
            queue_name=self.queue, consumer_name="confirmation-test", timeout_sec=1
        )
        self.assertIsNotNone(job)
        self.assertEqual(job["job_id"], ref)
        return job

    async def test_confirmation_fixture_and_refund_have_no_duplicate_effects(self):
        page = await self.client.get("/staging/happywan")
        self.assertEqual(page.status_code, 200)
        self.assertIn('id="quote-cost"', page.text)
        self.assertIn("Возврат подтверждён", page.text)
        for case, terminal in (("success", "delivered"), ("failure", "refunded")):
            with self.subTest(case=case):
                quote = await self.client.post("/staging/happywan/quote", json={"case": case})
                self.assertEqual(quote.status_code, 200)
                self.assertEqual(quote.json()["cost_tokens"], 1)
                ref = quote.json()["id"]
                self.refs.append(ref)
                prefix = f"/staging/happywan/jobs/{ref}"
                confirm = f"/staging/happywan/run/{case}"
                body = {"quote_id": ref}

                duplicate = await self.client.post(
                    confirm, content=f'{{"quote_id":"{ref}","\\u0071uote_id":"{ref}"}}',
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(duplicate.status_code, 422)
                denied = await self.client.post(confirm, json=body, headers={"Origin": "null"})
                self.assertEqual(denied.status_code, 403)
                pending = (await self.client.get(prefix)).json()
                self.assertEqual(pending["status"], "awaiting_confirmation")
                self.assertFalse(self.rows.get(ref))

                answers = await asyncio.gather(*(self.client.post(confirm, json=body) for _ in range(2)))
                self.assertEqual([(a.status_code, a.json()) for a in answers], [(200, {"id": ref})] * 2)
                job = await self.take_job(ref)
                await stage.process_confirmed(self.redis, job)
                await stage.process_confirmed(self.redis, job)
                if os.getenv("REDIS_URL"):
                    await queue_redis.ack_reliable_job(queue_name=self.queue, job=job)
                    self.assertEqual(await self.redis.xlen(self.stream), 0)
                else:
                    self.assertFalse(self.jobs)

                done = (await self.client.get(prefix)).json()
                self.assertEqual(done["status"], terminal)
                self.assertEqual(done["charged_tokens"], 1)
                expected_return = int(case == "failure")
                self.assertEqual(done["refunded_tokens"], expected_return)
                moves = sorted(row["delta_tokens"] for row in self.rows[ref].values())
                self.assertEqual(moves, [-1, 1] if expected_return else [-1])
                video = await self.client.get(prefix + "/video")
                if case == "success":
                    self.assertEqual(video.status_code, 200)
                    self.assertEqual(video.headers["content-type"], "video/mp4")
                    self.assertEqual(video.content, stage.FIXTURE.read_bytes())
                else:
                    self.assertEqual(video.status_code, 404)
                await self.redis.hset(stage.ui_state(ref), "expires_at", 0)
                replay = await self.client.post(confirm, json=body)
                self.assertEqual((replay.status_code, replay.json()), (200, {"id": ref}))
                self.assertEqual((await self.client.get(prefix)).json(), done)
                self.assertEqual(len(self.rows[ref]), 1 + expected_return)
                if os.getenv("REDIS_URL"):
                    self.assertEqual(await self.redis.xlen(self.stream), 0)
                else:
                    self.assertFalse(self.jobs)
