import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import billing_db
import worker_gen


CHARGE_REF = "4ac7662c-0ad8-4a63-a5d4-c055bb9d236a"
TASK_ID = "fixture-kie-task"


class SeedanceKieBillingLinkTests(unittest.TestCase):
    def test_links_the_original_debit_and_keeps_existing_metadata(self):
        client = MagicMock()
        table = client.table.return_value
        meta = {"provider_kind": "seedance_kie", "cost_tokens": 9}
        debit = SimpleNamespace(data=[{"id": "debit", "meta": meta}])
        table.select.return_value.eq.return_value.eq.return_value.lt.return_value.limit.return_value.execute.return_value = debit
        update = table.update.return_value
        update.eq.return_value.eq.return_value.execute.return_value = SimpleNamespace(data=[{"id": "debit"}])

        with patch.object(billing_db, "supabase", client):
            self.assertTrue(billing_db.record_seedance_kie_task_id(CHARGE_REF, TASK_ID))

        table.select.return_value.eq.assert_called_once_with("ref_id", CHARGE_REF)
        table.select.return_value.eq.return_value.eq.assert_called_once_with("reason", "seedance_video")
        table.update.assert_called_once_with({"meta": {**meta, "provider_task_id": TASK_ID}})
        update.eq.assert_called_once_with("id", "debit")
        self.assertEqual(json.loads(update.eq.return_value.eq.call_args.args[1]), meta)

    def test_replay_is_idempotent_and_conflicting_task_is_rejected(self):
        client = MagicMock()
        table = client.table.return_value
        meta = {"provider_kind": "seedance_kie", "provider_task_id": TASK_ID}
        debit = SimpleNamespace(data=[{"id": "debit", "meta": meta}])
        table.select.return_value.eq.return_value.eq.return_value.lt.return_value.limit.return_value.execute.return_value = debit

        with patch.object(billing_db, "supabase", client):
            self.assertTrue(billing_db.record_seedance_kie_task_id(CHARGE_REF, TASK_ID))
            self.assertFalse(billing_db.record_seedance_kie_task_id(CHARGE_REF, "other-task"))

        table.update.assert_not_called()


class SeedanceKieWorkerBillingTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_links_task_and_uses_same_reference_for_refund(self):
        async def failure_after_submission(**kwargs):
            await kwargs["on_task_id"](TASK_ID)
            raise RuntimeError("fixture generation failure")

        with (
            patch.object(worker_gen, "tg_send_message", new_callable=AsyncMock),
            patch.object(worker_gen, "run_seedance_kie_text_to_video",
                         new=AsyncMock(side_effect=failure_after_submission)),
            patch.object(worker_gen, "record_seedance_kie_task_id", return_value=True) as link,
            patch.object(worker_gen, "add_tokens") as refund,
        ):
            await worker_gen.handle_job({
                "type": "seedance_video",
                "provider_kind": "seedance_kie",
                "seedance_model": "seedance-kie-480p",
                "user_id": 301,
                "chat_id": 301,
                "prompt": "fixture",
                "charge_tokens": 9,
                "charge_ref_id": CHARGE_REF,
            })

        link.assert_called_once_with(CHARGE_REF, TASK_ID)
        self.assertEqual(refund.call_args.args, (301, 9))
        self.assertEqual(refund.call_args.kwargs["ref_id"], CHARGE_REF)
        self.assertEqual(refund.call_args.kwargs["meta"]["task_id"], TASK_ID)
