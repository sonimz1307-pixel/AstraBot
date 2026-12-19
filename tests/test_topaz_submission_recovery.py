from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class TopazPredictionStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_terminal_status_becomes_identity_bearing_failure(self):
        from unittest.mock import AsyncMock, patch
        from replicate_common import ReplicatePrediction
        from topaz_image_replicate import TopazPredictionFailedError, wait_topaz_image_prediction

        prediction = ReplicatePrediction(
            id="prediction-terminal-1",
            status="failed",
            raw={"id": "prediction-terminal-1", "status": "failed"},
            error="provider rejected image",
        )
        with patch("topaz_image_replicate.poll_prediction", new=AsyncMock(return_value=prediction)):
            with self.assertRaises(TopazPredictionFailedError) as caught:
                await wait_topaz_image_prediction("prediction-terminal-1")
        self.assertEqual(caught.exception.prediction_id, "prediction-terminal-1")
        self.assertEqual(caught.exception.status, "failed")

    async def test_poll_timeout_is_not_misclassified_as_provider_terminal_failure(self):
        from unittest.mock import AsyncMock, patch
        from replicate_common import ReplicateTimeoutError
        from topaz_image_replicate import TopazPredictionFailedError, wait_topaz_image_prediction

        timeout = ReplicateTimeoutError("poll timeout")
        with patch("topaz_image_replicate.poll_prediction", new=AsyncMock(side_effect=timeout)):
            with self.assertRaises(ReplicateTimeoutError) as caught:
                await wait_topaz_image_prediction("prediction-pending-1")
        self.assertNotIsInstance(caught.exception, TopazPredictionFailedError)


class TopazSubmissionRecoveryTests(unittest.TestCase):
    def test_terminal_failure_exception_preserves_prediction_identity(self):
        from topaz_image_replicate import TopazImageResult, TopazPredictionFailedError

        error = TopazPredictionFailedError("prediction-123", "failed", "provider failure")
        self.assertEqual(error.prediction_id, "prediction-123")
        self.assertEqual(error.status, "failed")
        self.assertEqual(str(error), "provider failure")
        result = TopazImageResult("prediction-123", "succeeded", "https://example.invalid/image.jpg", {})
        self.assertEqual(result.prediction_id, "prediction-123")

    def test_create_and_poll_are_separate_and_prediction_id_is_handed_off_first(self):
        source = (ROOT / "app" / "routers" / "web_workspace_api.py").read_text(encoding="utf-8")
        start = source.index("async def _run_workspace_topaz(")
        end = source.index("\ndef _strip_workspace_image_optional_columns", start)
        helper = source[start:end]
        create_at = helper.index("create_topaz_image_prediction(params)")
        persist_at = helper.index("on_prediction_id(task_id)")
        poll_at = helper.index("wait_topaz_image_prediction(task_id)")
        self.assertLess(create_at, persist_at)
        self.assertLess(persist_at, poll_at)
        self.assertNotIn("create_and_poll_prediction", helper)
        self.assertNotIn("run_topaz_image_upscale", helper)

    def test_worker_persists_pre_submit_marker_and_task_id_before_polling(self):
        source = (ROOT / "app" / "services" / "workspace_worker_jobs.py").read_text(encoding="utf-8")
        start = source.index('elif provider == "topaz_photo":')
        end = source.index('elif provider in {"two_images", "nano_banana_pro"}:', start)
        block = source[start:end]
        self.assertIn("TOPAZ_SUBMISSION_MARKER", block)
        self.assertIn("Topaz prior submission outcome is ambiguous", block)
        self.assertIn('"provider_task_id": task', block)
        self.assertIn('"updated_at": ww._utc_now_iso()', block)
        self.assertIn("prediction_id=topaz_task_id or None", block)
        self.assertLess(block.index("_persist_topaz_task_id(topaz_task_id)"), block.index("ww._run_workspace_topaz("))

    def test_topaz_source_image_is_persisted_before_enqueue_and_reused_on_recovery(self):
        router = (ROOT / "app" / "routers" / "web_workspace_api.py").read_text(encoding="utf-8")
        start = router.index("async def workspace_image_run")
        end = router.index('@router.post("/image/action")', start)
        route = router[start:end]
        persist = route.index('{"source_image_url": source_image_url}')
        verify = route.index('.select("source_image_url")', persist)
        enqueue = route.index('await (enqueue_image26_job if provider == "gpt_image_26" else enqueue_job)', verify)
        self.assertLess(persist, verify)
        self.assertLess(verify, enqueue)

        jobs = (ROOT / "app" / "services" / "workspace_worker_jobs.py").read_text(encoding="utf-8")
        start = jobs.index('elif provider == "topaz_photo":')
        end = jobs.index('elif provider in {"two_images", "nano_banana_pro"}:', start)
        block = jobs[start:end]
        self.assertIn('topaz_row.get("source_image_url")', block)
        self.assertIn('prediction_id=topaz_task_id or None', block)

    def test_topaz_refund_reason_is_bound_to_exact_source_debit(self):
        billing = (ROOT / "seedance25_billing.py").read_text(encoding="utf-8")
        wan_billing = (ROOT / "wan3_billing.py").read_text(encoding="utf-8")
        self.assertIn('"workspace_topaz_photo_refund": "workspace_topaz_photo"', billing)
        start = wan_billing.index("def refund_wan3_once(")
        end = wan_billing.index("\n\ndef _wan3_charge_row", start)
        refund = wan_billing[start:end]
        self.assertIn("REFUND_SOURCE_REASON_BY_REFUND_REASON.get(refund_reason)", refund)
        self.assertIn("refund_seedance25_once(", refund)
        self.assertIn("mark_wan3_refund_reconciled(", refund)

    def test_topaz_workspace_billing_uses_atomic_charge_and_refund(self):
        source = (ROOT / "app" / "routers" / "web_workspace_api.py").read_text(encoding="utf-8")
        start = source.index("    charged = False", source.index("async def workspace_image_run"))
        end = source.index("\n\n@router.post(\"/image/action\")", start)
        block = source[start:end]
        self.assertIn('if provider == "topaz_photo":', block)
        self.assertIn("charge_wan3_once(", block)
        self.assertIn("mark_wan3_refund_pending(", block)
        self.assertIn("refund_wan3_once(", block)
        self.assertIn('"workspace_topaz_photo_refund"', block)
        self.assertIn('"workspace_topaz_photo"', block)


    def test_workspace_image_consumer_dispatches_topaz_via_generic_workspace_job(self):
        worker = (ROOT / "worker_workspace_image.py").read_text(encoding="utf-8")
        jobs = (ROOT / "app" / "services" / "workspace_worker_jobs.py").read_text(encoding="utf-8")
        router = (ROOT / "app" / "routers" / "web_workspace_api.py").read_text(encoding="utf-8")
        self.assertIn('if kind == "workspace_image_run":', worker)
        self.assertIn("await process_workspace_image_job(job)", worker)
        self.assertIn('elif provider == "topaz_photo":', jobs)
        self.assertIn('"topaz_photo"', router)
        self.assertIn("WORKSPACE_IMAGE_QUEUE_NAME", router)
        # Topaz is a Workspace provider here; do not claim a dedicated Telegram
        # Topaz queue/handler exists unless one is explicitly added and tested.
        self.assertNotIn("telegram_topaz", worker.lower())


    def test_stale_topaz_prediction_is_requeued_with_same_provider_task_id(self):
        scanner = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        start = scanner.index("async def _wan3_reconcile_refunds_once")
        end = scanner.index("async def _wan3_refund_reconciler_loop", start)
        block = scanner[start:end]
        task_guard = block.index("if generation_task_id and not topaz_terminal_failure_confirmed:")
        stream_check = block.index("wan3_reliable_enqueue_known", task_guard)
        recovery = block[task_guard:stream_check]
        self.assertIn("TOPAZ_STALE_RECOVERY_SEC", recovery)
        self.assertIn('generation_status == "processing"', recovery)
        self.assertIn('"resume_task_id": generation_task_id', recovery)
        self.assertIn('"provider_task_id": generation_task_id', recovery)
        self.assertIn('enqueue_job(', recovery)
        self.assertIn('queue_name=WORKSPACE_IMAGE_QUEUE_NAME', recovery)
        self.assertIn("dedupe_ttl_sec=TOPAZ_RECOVERY_ENQUEUE_TTL_SEC", recovery)
        self.assertLess(task_guard, stream_check)

    def test_confirmed_topaz_terminal_failure_refunds_before_wan3_stream_lookup(self):
        scanner = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        start = scanner.index("async def _wan3_reconcile_refunds_once")
        end = scanner.index("async def _wan3_refund_reconciler_loop", start)
        block = scanner[start:end]
        terminal = block.index("if topaz_terminal_failure_confirmed:")
        refund = block.index("refund_wan3_once", terminal)
        stream = block.index("wan3_reliable_enqueue_known", terminal)
        self.assertLess(terminal, refund)
        self.assertLess(refund, stream)
        self.assertIn('"stage": "provider_terminal_failure"', block[terminal:stream])
        self.assertIn('"provider_task_id": generation_task_id', block[terminal:stream])
        self.assertIn('stage="topaz_provider_terminal_failure"', block[terminal:stream])

        guard_start = block.index("if (\\n                bool(meta.get(\\"wan3_manual_review_required\\"))")
        guard_end = block.index("):\\n                # An ambiguous provider submission", guard_start)
        guard = block[guard_start:guard_end]
        self.assertGreaterEqual(guard.count("and not topaz_terminal_failure_confirmed"), 2)

    def test_topaz_legacy_queue_is_not_mistaken_for_missing_wan3_stream_job(self):
        scanner = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        start = scanner.index("async def _wan3_reconcile_refunds_once")
        end = scanner.index("async def _wan3_refund_reconciler_loop", start)
        block = scanner[start:end]
        topaz_guard = block.index('if charge_reason == "workspace_topaz_photo":')
        stream_check = block.index("wan3_reliable_enqueue_known", topaz_guard)
        self.assertIn('billing_supabase.table("workspace_image_generations")', block[topaz_guard:stream_check])
        self.assertIn('generation_status not in {"failed", "cancelled"}', block[topaz_guard:stream_check])
        self.assertIn('"topaz_manual_review_required": True', block[topaz_guard:stream_check])
        self.assertIn('generation_error_code == "topaz_provider_submission_started"', block[topaz_guard:stream_check])
        self.assertIn('"topaz_provider_submission_started": True', block[topaz_guard:stream_check])
        self.assertLess(topaz_guard, stream_check)

    def test_topaz_recovery_is_scanned_and_submission_evidence_is_in_billing_ledger(self):
        billing = (ROOT / "wan3_billing.py").read_text(encoding="utf-8")
        scanner = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        jobs = (ROOT / "app" / "services" / "workspace_worker_jobs.py").read_text(encoding="utf-8")
        self.assertIn('"workspace_topaz_photo"', billing)
        self.assertIn('meta.get("topaz_provider_submission_started")', scanner)
        self.assertIn('"topaz_provider_submission_started": True', jobs)
        self.assertIn('"provider_task_id": task', jobs)
        self.assertIn('stage="topaz_workspace_completed"', jobs)
        self.assertIn('charge_reason="workspace_topaz_photo"', jobs)

    def test_confirmed_terminal_topaz_failure_is_refundable_but_ambiguous_failure_is_not(self):
        adapter = (ROOT / "topaz_image_replicate.py").read_text(encoding="utf-8")
        jobs = (ROOT / "app" / "services" / "workspace_worker_jobs.py").read_text(encoding="utf-8")
        scanner = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        self.assertIn("class TopazPredictionFailedError", adapter)
        self.assertIn('done.status in {"failed", "canceled", "aborted"}', adapter)
        self.assertIn("saved_task_id != e.prediction_id", jobs)
        self.assertIn('"topaz_provider_terminal_failure"', jobs)
        self.assertIn('"topaz_provider_terminal_failure_confirmed": True', jobs)
        self.assertIn('"topaz_manual_review_required": False', jobs)
        self.assertIn('"topaz_recovery_note": None', jobs)
        self.assertIn("topaz_terminal_failure_confirmed", scanner)
        self.assertIn('and not topaz_terminal_failure_confirmed', scanner)
        self.assertIn('and not bool(meta.get("topaz_provider_terminal_failure_confirmed"))', scanner)

    def test_ambiguous_topaz_failures_are_not_auto_refunded(self):
        source = (ROOT / "app" / "services" / "workspace_worker_jobs.py").read_text(encoding="utf-8")
        start = source.index("    except Exception as e:", source.index('elif provider == "topaz_photo":'))
        end = source.index("        if isinstance(e, GPTImage26KIEPendingError):", start)
        block = source[start:end]
        self.assertIn('if provider == "topaz_photo":', block)
        self.assertIn("A timeout, transport failure or unknown response", block)
        self.assertLess(block.index('if provider == "topaz_photo":'), block.index("if charge_tokens > 0:") if "if charge_tokens > 0:" in block else len(block))


if __name__ == "__main__":
    unittest.main()
