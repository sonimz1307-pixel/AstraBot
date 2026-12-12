import unittest
from unittest.mock import AsyncMock, patch
from nano_banana_3_submission import submit_nb3
from nano_banana_3_billing import BillingConflict, BillingUnconfirmed
from nano_banana_3_pricing import NanoBanana3QuoteMismatch
from nano_banana_3_queue import NanoBanana3EnqueueUnknown


class Redis:
    def __init__(self):
        self.data = {}
    async def set(self, key, value, nx=False):
        if nx and key in self.data:
            return False
        self.data[key] = value
        return True
    async def get(self, key):
        return self.data.get(key)


class SubmissionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.contract = patch("nano_banana_3_submission.require_charge_rpc_contract")
        self.contract.start()
        self.addCleanup(self.contract.stop)
        self.redis = Redis()
        self.enqueue = AsyncMock()
        async def persist(job):
            return {"id": job["generation_id"], "user_id": job["user_id"],
                    "provider": job["provider"], "status": "queued"}
        self.persist = AsyncMock(side_effect=persist)
        self.args = dict(redis=self.redis, db=object(), user_id=42, billing_user_id=42,
            request_id="bc774c91-42bd-48f2-a4ef-8558d7e936cb", expected_tokens="2",
            prompt="test", mode="text_to_image", resolution="1K", aspect_ratio="auto",
            background="auto", output_format="png", ensure_generation=self.persist, enqueue=self.enqueue,
            env={f"NABEX_NB3_TOKENS_{s}":str(n) for s,n in zip(("1K","2K","4K","8K"),(2,3,5,9))})
        self.patcher = patch("nano_banana_3_submission.charge_once")
        self.debit = self.patcher.start()
        self.addCleanup(self.patcher.stop)

    async def test_unverified_billing_contract_fails_before_side_effects(self):
        with patch("nano_banana_3_submission.require_charge_rpc_contract",
                   side_effect=BillingUnconfirmed("not verified")):
            with self.assertRaises(BillingUnconfirmed):
                await submit_nb3(**self.args)
        self.assertEqual(self.redis.data, {})
        self.persist.assert_not_awaited()
        self.debit.assert_not_called()
        self.enqueue.assert_not_awaited()

    async def test_persist_debit_enqueue_order(self):
        async def enqueue(job):
            self.assertTrue(self.redis.data)
            self.persist.assert_awaited_once()
            self.debit.assert_called_once()
            self.assertEqual(job["job_id"],job["generation_id"])
            self.assertEqual(job["charge_ref_id"],job["generation_id"])
        self.enqueue.side_effect = enqueue
        result = await submit_nb3(**self.args)
        self.assertEqual(result["tokens_required"],2)

    async def test_retry_uses_identical_job_and_charge_ref(self):
        self.enqueue.side_effect = [NanoBanana3EnqueueUnknown("unknown"),None]
        with self.assertRaises(NanoBanana3EnqueueUnknown):
            await submit_nb3(**self.args)
        await submit_nb3(**self.args)
        self.assertEqual(self.enqueue.await_args_list[0],self.enqueue.await_args_list[1])
        self.assertEqual(self.debit.call_args_list[0],self.debit.call_args_list[1])
        self.assertEqual(len(self.redis.data),1)

    async def test_changed_request_rejected_before_debit(self):
        await submit_nb3(**self.args)
        with self.assertRaises(BillingConflict):
            await submit_nb3(**{**self.args,"prompt":"changed"})
        self.assertEqual(self.debit.call_count,1)
        self.assertEqual(self.enqueue.await_count,1)

    async def test_unconfirmed_debit_never_enqueues(self):
        self.debit.side_effect = BillingUnconfirmed("unknown")
        with self.assertRaises(BillingUnconfirmed):
            await submit_nb3(**self.args)
        self.enqueue.assert_not_awaited()
        self.assertTrue(self.redis.data)

    async def test_stale_quote_no_side_effects(self):
        with self.assertRaises(NanoBanana3QuoteMismatch):
            await submit_nb3(**{**self.args,"expected_tokens":"1"})
        self.assertFalse(self.redis.data)
        self.persist.assert_not_awaited()
        self.debit.assert_not_called()
        self.enqueue.assert_not_awaited()

    async def test_persistence_failure_prevents_debit(self):
        self.persist.side_effect = RuntimeError("offline")
        with self.assertRaises(RuntimeError):
            await submit_nb3(**self.args)
        self.debit.assert_not_called()
        self.enqueue.assert_not_awaited()

    async def test_terminal_row_never_recharges_or_enqueues(self):
        async def terminal(job):
            return {"id":job["generation_id"],"user_id":42,"provider":"nano_banana_3","status":"completed"}
        self.persist.side_effect = terminal
        self.assertEqual((await submit_nb3(**self.args))["status"],"completed")
        self.debit.assert_not_called()
        self.enqueue.assert_not_awaited()

    async def test_wrong_owner_never_debits(self):
        async def wrong(job):
            return {"id":job["generation_id"],"user_id":999,"provider":"nano_banana_3","status":"queued"}
        self.persist.side_effect = wrong
        with self.assertRaises(BillingConflict):
            await submit_nb3(**self.args)
        self.debit.assert_not_called()
        self.enqueue.assert_not_awaited()

    async def test_redis_unavailable_never_debits(self):
        self.redis.set = AsyncMock(side_effect=RuntimeError("offline"))
        with self.assertRaises(BillingUnconfirmed):
            await submit_nb3(**self.args)
        self.debit.assert_not_called()
        self.persist.assert_not_awaited()
