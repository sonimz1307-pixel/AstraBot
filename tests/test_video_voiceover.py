import os
import unittest
from unittest.mock import AsyncMock, patch

import video_voiceover as voiceover


class VideoVoiceoverTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "NABEX_VIDEO_VOICEOVER_PROVIDER": "kie",
            "KIE_API_TOKEN": "unit-test-key",
            "NABEX_VIDEO_VOICEOVER_PUBLIC_URL": "https://voiceover.test",
            "NABEX_VIDEO_VOICEOVER_CALLBACK_SECRET": "unit-test-secret",
        }))
        self.row = {
            "id": "job", "user_id": 7, "status": "queued", "cost_tokens": 3,
            "text": "Test voiceover", "voice_id": next(iter(voiceover.KIE_TTS_VOICE_IDS)),
        }
        self.ledger = []
        self.job = {"kind": voiceover.QUEUE, "job_id": self.row["id"]}
        self.enterContext(patch.object(voiceover, "get_job", side_effect=lambda _: self.row.copy()))
        self.enterContext(patch.object(voiceover, "_settle", side_effect=self.settle))
        self.enterContext(patch.object(voiceover, "_update", side_effect=self.update))
        self.enterContext(patch.object(voiceover, "record_task_id", side_effect=self.record_task_id))
        self.store_audio = self.enterContext(patch.object(voiceover, "_upload_storage_bytes"))
        self.render = self.enterContext(patch.object(voiceover, "_render"))
        self.tts = self.enterContext(patch.object(voiceover.ElevenTTS, "tts", new_callable=AsyncMock))
        self.tts.side_effect = self.synthesize

    async def synthesize(self, *, resume_task_id, on_task_id, **kwargs):
        if not resume_task_id:
            await on_task_id("provider-task")
        return b"test audio"

    def update(self, job_id, fields, reserve=False):
        if self.row["status"] != "processing" or (reserve and self.row.get("submission_started_at")):
            return False
        self.row.update(fields)
        return True

    def record_task_id(self, job_id, task_id):
        if self.row.get("task_id"):
            return self.row["task_id"] == task_id
        return self.update(job_id, {"task_id": task_id})

    def settle(self, job_id, action):
        if action == "charge":
            if not self.row.get("charged_at"):
                self.ledger.append(-self.row["cost_tokens"])
                self.row.update(status="processing", charged_at=True)
            return "charged"
        if not self.row.get("refunded_at"):
            self.ledger.append(self.row["cost_tokens"])
            self.row.update(status="failed", refunded_at=True)
        return "refunded"

    async def run_worker(self):
        await voiceover.process(self.job, voiceover.QUEUE)

    async def test_restart_before_result_publication_reuses_audio_and_output_id(self):
        self.render.side_effect = [InterruptedError("worker stopped"), None]
        with self.assertRaises(InterruptedError):
            await self.run_worker()
        self.assertEqual(self.row["status"], "processing")
        self.assertEqual(self.row["task_id"], "provider-task")
        await self.run_worker()
        await self.run_worker()
        self.assertEqual(self.row["status"], "completed")
        self.assertEqual(self.row["output_path"], "7/voiceover/job/video.mp4")
        self.assertEqual(self.render.call_args_list[0].args[2], self.render.call_args_list[1].args[2])
        self.store_audio.assert_called_once()
        self.tts.assert_awaited_once()
        self.assertEqual(self.ledger, [-3])

    async def test_confirmed_failure_refunds_and_leaves_no_video_on_replay(self):
        self.tts.side_effect = voiceover.ElevenTTSTaskFailed("Provider rejected the request")
        await self.run_worker()
        await self.run_worker()
        self.assertEqual(self.row["status"], "failed")
        self.assertEqual(self.ledger, [-3, 3])
        self.assertNotIn("output_path", self.row)
        self.render.assert_not_called()
        self.tts.assert_awaited_once()

    async def test_retry_after_lost_create_response_never_calls_provider_again(self):
        self.row.update(submission_started_at=True)
        with self.assertRaisesRegex(RuntimeError, "Подтверждение"):
            await self.run_worker()
        self.tts.assert_not_awaited()
        self.assertEqual(self.ledger, [-3])

    async def test_callback_restores_accepted_job_after_lost_response_and_restart(self):
        submissions = []

        async def provider(*, resume_task_id, callback_url, **kwargs):
            if not resume_task_id:
                submissions.append(callback_url)
                raise TimeoutError("provider accepted the job but the response was lost")
            self.assertEqual(resume_task_id, "accepted-task")
            return b"test audio"

        self.tts.side_effect = provider
        with self.assertRaises(TimeoutError):
            await self.run_worker()
        with self.assertRaisesRegex(RuntimeError, "Подтверждение"):
            await self.run_worker()
        self.assertTrue(voiceover.record_task_id("job", "accepted-task"))
        self.assertTrue(voiceover.record_task_id("job", "accepted-task"))
        self.assertFalse(voiceover.record_task_id("job", "different-task"))
        await self.run_worker()
        await self.run_worker()

        self.assertEqual(submissions, [voiceover.callback_url("job")])
        self.assertEqual(self.row["status"], "completed")
        self.assertEqual(self.row["output_path"], "7/voiceover/job/video.mp4")
        self.render.assert_called_once()
        self.assertEqual(self.ledger, [-3])

    async def test_confirmed_export_failure_refunds_once(self):
        self.render.side_effect = voiceover.ElevenTTSTaskFailed("export failed")
        await self.run_worker()
        await self.run_worker()
        self.assertEqual(self.ledger, [-3, 3])
        self.assertEqual(self.row["status"], "failed")
        self.render.assert_called_once()
