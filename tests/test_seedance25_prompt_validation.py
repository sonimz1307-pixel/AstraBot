import ast
import json
import os
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from pathlib import Path
from typing import Any, Dict, Tuple
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from app.routers import web_workspace_api as workspace_api
from starlette.datastructures import FormData

import seedance_25_kie as kie
from app.routers import web_workspace_api

ROOT = Path(__file__).resolve().parents[1]


class FakeRequest:
    def __init__(self, fields):
        self.fields = fields

    async def form(self):
        items = list(self.fields.items()) if isinstance(self.fields, dict) else list(self.fields)
        return FormData(items)


class FakeUpload:
    def __init__(self, filename, content_type, size):
        self.filename = filename
        self.content_type = content_type
        self.size = size
        self.read_calls = 0

    async def read(self):
        self.read_calls += 1
        raise AssertionError("Seedance upload body must not be read before early count/size validation.")


def _telegram_prompt_helpers():
    tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
    wanted = {"_seedance_prompt_state_key", "_seedance_prompt_append_part"}
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in wanted]
    if {node.name for node in nodes} != wanted:
        raise AssertionError("Telegram Seedance prompt helpers changed; update this test deliberately.")
    namespace = {
        "Dict": Dict,
        "Any": Any,
        "Tuple": Tuple,
        "seedance25_prompt_length": kie.seedance25_prompt_length,
        "_now": lambda: 1,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "main.py", "exec"), namespace)
    return namespace["_seedance_prompt_append_part"]


class Seedance25PromptLimitTests(unittest.IsolatedAsyncioTestCase):
    def test_provider_limit_cannot_be_raised_by_environment(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "30000",
                "SEEDANCE25_PROMPT_UI_MAX": "30000",
            },
        ):
            self.assertEqual(20480, kie.seedance25_prompt_max_chars())

    def test_default_limit_matches_kie_support_confirmation(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "",
                "SEEDANCE25_PROMPT_UI_MAX": "",
            },
        ):
            self.assertEqual(20480, kie.seedance25_prompt_max_chars())

    def test_lower_deployment_limit_is_preserved(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "18000",
                "SEEDANCE25_PROMPT_UI_MAX": "20000",
            },
        ):
            self.assertEqual(18000, kie.seedance25_prompt_max_chars())

    def test_utf16_length_counts_emoji_conservatively(self):
        self.assertEqual(1, kie.seedance25_prompt_length("я"))
        self.assertEqual(2, kie.seedance25_prompt_length("😀"))
        self.assertEqual(3, kie.seedance25_prompt_length("я😀"))

    def test_adapter_accepts_exact_limit_and_rejects_next_character(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "30000",
                "SEEDANCE25_PROMPT_UI_MAX": "30000",
            },
        ):
            self.assertEqual(20480, len(kie.validate_seedance25_prompt("x" * 20480)))
            self.assertEqual(20480, len(kie._clean_prompt("x" * 20480)))
            with self.assertRaises(kie.Seedance25KieError):
                kie.validate_seedance25_prompt("x" * 20481)
            with self.assertRaises(kie.Seedance25KieError):
                kie._clean_prompt("x" * 20481)

    def test_utf16_boundary_rejects_prompt_when_emoji_use_two_units(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "30000",
                "SEEDANCE25_PROMPT_UI_MAX": "30000",
            },
        ):
            self.assertEqual(20480, kie.seedance25_prompt_length("😀" * 10240))
            with self.assertRaises(kie.Seedance25KieError):
                kie.validate_seedance25_prompt("😀" * 10241)


    def test_telegram_prompt_collection_accepts_exact_utf16_limit_and_rejects_overflow(self):
        append_part = _telegram_prompt_helpers()
        state = {"mode": "seedance_t2v"}
        exact_limit_prompt = "😀" * 10240

        ok, error, parts, measured = append_part(
            state, exact_limit_prompt, 20480, utf16_count=True
        )
        self.assertTrue(ok, error)
        self.assertEqual(parts, 1)
        self.assertEqual(measured, 20480)

        ok, error, parts, measured = append_part(
            state, "x", 20480, utf16_count=True
        )
        self.assertFalse(ok)
        self.assertIn("20483", error)
        self.assertEqual(parts, 1)
        self.assertEqual(measured, 20480)
        self.assertEqual(
            state["seedance_t2v"]["prompt"],
            exact_limit_prompt,
            "Rejected overflow must not mutate the saved Telegram prompt.",
        )

    def test_telegram_seedance25_handler_enables_utf16_measurement(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn(
            "utf16_count=provider_kind == \"seedance25\"",
            source,
            "Seedance 2.5 Telegram prompt parts must use UTF-16 code units.",
        )

    async def test_workspace_api_rejects_over_limit_before_billing_or_enqueue(self):
        request = FakeRequest({
            "provider": "seedance25",
            "model": "seedance25-720p",
            "mode": "text_to_video",
            "prompt": "x" * 20481,
            "duration": "5",
            "resolution": "720p",
            "aspect_ratio": "16:9",
            "max_tokens": "24",
        })

        with patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_GENERATION_ENABLED", True), \
             patch.object(web_workspace_api, "ensure_user_row") as ensure_user, \
             patch.object(web_workspace_api, "get_balance") as get_balance, \
             patch.object(web_workspace_api, "_workspace_video_charge_spec") as quote, \
             patch.object(web_workspace_api, "add_tokens") as debit:
            with self.assertRaises(HTTPException) as raised:
                await web_workspace_api.workspace_video_run(
                    request, {"telegram_user_id": 123}
                )

        self.assertEqual(raised.exception.status_code, 400)
        self.assertIn("20480", str(raised.exception.detail).replace(" ", ""))
        ensure_user.assert_not_called()
        get_balance.assert_not_called()
        quote.assert_not_called()
        debit.assert_not_called()


    async def test_workspace_api_blocks_unapproved_workspace_tariff_before_billing_or_enqueue(self):
        request = FakeRequest({
            "provider": "seedance25",
            "model": "seedance25-720p",
            "mode": "text_to_video",
            "prompt": "A calm cinematic landscape.",
            "duration": "5",
            "resolution": "720p",
            "aspect_ratio": "16:9",
            "max_tokens": "24",
            "client_request_id": "seedance25-tariff-not-approved-001",
        })

        with patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_TARIFF_APPROVED", False), \
             patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_GENERATION_ENABLED", True), \
             patch.object(web_workspace_api, "get_workspace_generation_row", return_value=None), \
             patch.object(web_workspace_api, "ensure_user_row") as ensure_user, \
             patch.object(web_workspace_api, "get_balance") as get_balance, \
             patch.object(web_workspace_api, "_workspace_video_charge_spec") as quote, \
             patch.object(web_workspace_api, "charge_seedance25_once") as atomic_charge, \
             patch.object(web_workspace_api, "add_tokens") as debit, \
             patch.object(web_workspace_api, "enqueue_reliable_job") as enqueue:
            with self.assertRaises(HTTPException) as raised:
                await web_workspace_api.workspace_video_run(
                    request, {"telegram_user_id": 123}
                )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("ещё не согласован", str(raised.exception.detail))
        ensure_user.assert_not_called()
        get_balance.assert_not_called()
        quote.assert_not_called()
        atomic_charge.assert_not_called()
        debit.assert_not_called()
        enqueue.assert_not_awaited()


    async def test_workspace_api_blocks_valid_seedance25_request_before_billing_or_enqueue(self):
        request = FakeRequest({
            "provider": "seedance25",
            "model": "seedance25-720p",
            "mode": "text_to_video",
            "prompt": "A calm cinematic landscape.",
            "duration": "5",
            "resolution": "720p",
            "aspect_ratio": "16:9",
            "max_tokens": "24",
        })

        with patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_TARIFF_APPROVED", True), \
             patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_GENERATION_ENABLED", False), \
             patch.object(web_workspace_api, "ensure_user_row") as ensure_user, \
             patch.object(web_workspace_api, "get_balance") as get_balance, \
             patch.object(web_workspace_api, "_workspace_video_charge_spec") as quote, \
             patch.object(web_workspace_api, "charge_seedance25_once") as atomic_charge, \
             patch.object(web_workspace_api, "add_tokens") as debit, \
             patch.object(web_workspace_api, "enqueue_reliable_job") as enqueue:
            with self.assertRaises(HTTPException) as raised:
                await web_workspace_api.workspace_video_run(
                    request, {"telegram_user_id": 123}
                )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("Tokens were not charged", str(raised.exception.detail))
        ensure_user.assert_not_called()
        get_balance.assert_not_called()
        quote.assert_not_called()
        atomic_charge.assert_not_called()
        debit.assert_not_called()
        enqueue.assert_not_awaited()


    async def test_workspace_api_requires_client_request_id_before_billing_or_enqueue(self):
        request = FakeRequest({
            "provider": "seedance25",
            "model": "seedance25-720p",
            "mode": "text_to_video",
            "prompt": "A calm cinematic landscape.",
            "duration": "5",
            "resolution": "720p",
            "aspect_ratio": "16:9",
            "max_tokens": "24",
        })

        with patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_TARIFF_APPROVED", True), \
             patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_GENERATION_ENABLED", True), \
             patch.object(web_workspace_api, "ensure_user_row") as ensure_user, \
             patch.object(web_workspace_api, "get_balance") as get_balance, \
             patch.object(web_workspace_api, "_workspace_video_charge_spec") as quote, \
             patch.object(web_workspace_api, "charge_seedance25_once") as atomic_charge, \
             patch.object(web_workspace_api, "enqueue_reliable_job") as enqueue:
            with self.assertRaises(HTTPException) as raised:
                await web_workspace_api.workspace_video_run(
                    request, {"telegram_user_id": 123}
                )

        self.assertEqual(raised.exception.status_code, 422)
        self.assertIn("защиты от повторного списания", str(raised.exception.detail))
        ensure_user.assert_not_called()
        get_balance.assert_not_called()
        quote.assert_not_called()
        atomic_charge.assert_not_called()
        enqueue.assert_not_awaited()


    async def test_workspace_api_stops_if_atomic_charge_exists_without_generation_row(self):
        request = FakeRequest({
            "provider": "seedance25",
            "model": "seedance25-720p",
            "mode": "text_to_video",
            "prompt": "A calm cinematic landscape.",
            "duration": "5",
            "resolution": "720p",
            "aspect_ratio": "16:9",
            "max_tokens": "12",
            "client_request_id": "seedance25-already-charged-001",
        })

        with patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_TARIFF_APPROVED", True), \
             patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_GENERATION_ENABLED", True), \
             patch.object(web_workspace_api, "get_workspace_generation_row", return_value=None) as get_generation, \
             patch.object(web_workspace_api, "ensure_user_row"), \
             patch.object(web_workspace_api, "get_balance", return_value=1000), \
             patch.object(
                 web_workspace_api,
                 "_workspace_video_charge_spec",
                 return_value={
                     "tokens": 12,
                     "charge_reason": "seedance25_video",
                     "refund_reason": "seedance25_video_refund",
                     "meta": {"origin": "workspace_video", "provider": "seedance25"},
                 },
             ), \
             patch.object(
                 web_workspace_api,
                 "charge_seedance25_once",
                 return_value={"ok": True, "charged": False, "already_charged": True},
             ) as atomic_charge, \
             patch.object(web_workspace_api, "_insert_workspace_generation") as insert_generation, \
             patch.object(web_workspace_api, "enqueue_reliable_job", new=AsyncMock()) as enqueue:
            with self.assertRaises(HTTPException) as raised:
                await web_workspace_api.workspace_video_run(
                    request, {"telegram_user_id": 123}
                )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("запросу уже существует", str(raised.exception.detail))
        self.assertEqual(get_generation.call_count, 2)
        atomic_charge.assert_called_once()
        insert_generation.assert_not_called()
        enqueue.assert_not_awaited()


    async def test_workspace_api_stops_if_atomic_charge_is_not_confirmed(self):
        request = FakeRequest({
            "provider": "seedance25",
            "model": "seedance25-720p",
            "mode": "text_to_video",
            "prompt": "A calm cinematic landscape.",
            "duration": "5",
            "resolution": "720p",
            "aspect_ratio": "16:9",
            "max_tokens": "12",
            "client_request_id": "seedance25-unconfirmed-charge-001",
        })

        with patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_TARIFF_APPROVED", True), \
             patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_GENERATION_ENABLED", True), \
             patch.object(web_workspace_api, "get_workspace_generation_row", return_value=None), \
             patch.object(web_workspace_api, "ensure_user_row"), \
             patch.object(web_workspace_api, "get_balance", return_value=1000), \
             patch.object(
                 web_workspace_api,
                 "_workspace_video_charge_spec",
                 return_value={
                     "tokens": 12,
                     "charge_reason": "seedance25_video",
                     "refund_reason": "seedance25_video_refund",
                     "meta": {"origin": "workspace_video", "provider": "seedance25"},
                 },
             ), \
             patch.object(
                 web_workspace_api,
                 "charge_seedance25_once",
                 return_value={"ok": True, "charged": False, "already_charged": False},
             ) as atomic_charge, \
             patch.object(web_workspace_api, "_insert_workspace_generation") as insert_generation, \
             patch.object(web_workspace_api, "enqueue_reliable_job", new=AsyncMock()) as enqueue:
            with self.assertRaises(HTTPException) as raised:
                await web_workspace_api.workspace_video_run(
                    request, {"telegram_user_id": 123}
                )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("не подтверждено", str(raised.exception.detail))
        atomic_charge.assert_called_once()
        insert_generation.assert_not_called()
        enqueue.assert_not_awaited()


    async def _call_kie_response(self, payload):
        class FakeResponse:
            status_code = 200
            text = str(payload)

            def json(self):
                return payload

        client = AsyncMock()
        client.request.return_value = FakeResponse()
        with patch.object(kie, "_auth_headers", return_value={"Authorization": "Bearer test"}):
            return await kie._request_json(
                client,
                "POST",
                "/api/v1/jobs/createTask",
                payload={"model": kie.SEEDANCE25_MODEL_ID, "input": {"prompt": "fixture"}},
            )

    async def test_http_200_with_provider_error_code_is_rejected(self):
        with self.assertRaises(kie.Seedance25KieError) as raised:
            await self._call_kie_response({
                "code": 422,
                "msg": "Prompt exceeds maximum length",
                "data": {},
            })
        self.assertIn("422", str(raised.exception))
        self.assertIn("Prompt exceeds maximum length", str(raised.exception))

    async def test_missing_provider_code_is_not_assumed_success(self):
        with self.assertRaises(kie.Seedance25KieError) as raised:
            await self._call_kie_response({
                "msg": "success",
                "data": {"taskId": "fixture-task"},
            })
        self.assertIn("missing code", str(raised.exception))

    async def test_only_documented_provider_code_200_is_accepted(self):
        payload = {
            "code": 200,
            "msg": "success",
            "data": {"taskId": "fixture-task"},
        }
        self.assertEqual(await self._call_kie_response(payload), payload)

    async def test_legacy_zero_code_is_rejected_for_seedance25(self):
        with self.assertRaises(kie.Seedance25KieError) as raised:
            await self._call_kie_response({
                "code": 0,
                "msg": "success",
                "data": {"taskId": "fixture-task"},
            })
        self.assertIn("API error (0)", str(raised.exception))


class Seedance25EarlyUploadValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_reference_count_and_known_size_limits_reject_before_reading_uploads(self):
        base_fields = [
            ("provider", "seedance25"),
            ("model", "seedance25-720p"),
            ("mode", "omni_reference"),
            ("prompt", "A short reference validation fixture."),
            ("duration", "5"),
            ("resolution", "720p"),
            ("aspect_ratio", "16:9"),
            ("max_tokens", "24"),
        ]
        cases = [
            ("reference_images", 31, 1, "30 image references"),
            ("reference_videos", 11, 1, "10 video references"),
            ("reference_audios", 11, 1, "10 audio references"),
            ("reference_images", 1, 30 * 1024 * 1024 + 1, "30 МБ"),
            ("reference_videos", 1, 200 * 1024 * 1024 + 1, "200 МБ"),
            ("reference_audios", 1, 15 * 1024 * 1024 + 1, "15 МБ"),
        ]

        for field, count, size, expected_detail in cases:
            with self.subTest(field=field, count=count, size=size):
                uploads = [
                    FakeUpload(
                        filename=f"reference-{index + 1}." + {
                            "reference_images": "png",
                            "reference_videos": "mp4",
                            "reference_audios": "wav",
                        }[field],
                        content_type={
                            "reference_images": "image/png",
                            "reference_videos": "video/mp4",
                            "reference_audios": "audio/wav",
                        }[field],
                        size=size,
                    )
                    for index in range(count)
                ]
                fields = base_fields + [(field, upload) for upload in uploads]
                request = FakeRequest(fields)

                with patch.object(web_workspace_api, "SEEDANCE25_WORKSPACE_GENERATION_ENABLED", True):
                    with self.assertRaises(HTTPException) as raised:
                        await web_workspace_api.workspace_video_run(
                            request, {"telegram_user_id": 123}
                        )

                self.assertEqual(raised.exception.status_code, 400)
                self.assertIn(expected_detail, str(raised.exception.detail))
                self.assertTrue(
                    all(upload.read_calls == 0 for upload in uploads),
                    "Rejected Seedance reference batches must be stopped before reading file bodies.",
                )


class Seedance25WorkspaceEarlyGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_workspace_launch_is_rejected_before_upload_billing_or_enqueue(self):
        self.assertFalse(workspace_api.SEEDANCE25_WORKSPACE_GENERATION_ENABLED)
        request = FakeRequest({
            "provider": "seedance25",
            "model": "seedance25-720p",
            "mode": "text_to_video",
            "prompt": "must remain blocked",
        })
        with (
            patch.object(workspace_api, "add_tokens") as debit,
            patch.object(workspace_api, "_workspace_video_charge_spec") as price,
            patch.object(workspace_api, "enqueue_job") as enqueue,
            patch.object(workspace_api, "create_workspace_upload_record") as upload_record,
            patch.object(workspace_api, "_upload_workspace_input_image") as upload_image,
        ):
            with self.assertRaises(HTTPException) as raised:
                await workspace_api.workspace_video_run(
                    request, {"telegram_user_id": 123}
                )
        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("Tokens were not charged", raised.exception.detail)
        debit.assert_not_called()
        price.assert_not_called()
        enqueue.assert_not_called()
        upload_record.assert_not_called()
        upload_image.assert_not_called()

    async def test_seedance26_admission_preserves_all_qualities_and_replays_without_billing(self):
        prices = json.dumps({
            "nabex_token_kopecks": 1000,
            "payment_fee_bps": 300,
            "toapis_cost_kopecks": {"720p": {"5,0": 6501}, "1080p": {"5,0": 9000}, "4k": {"5,0": 16000}},
        })
        rows = {}

        def store(row):
            rows[row["id"]] = row
            return row["id"]

        user = {"telegram_user_id": 123}
        with (
            patch.dict(os.environ, {"SEEDANCE26_PRICE_TABLE": prices}),
            patch.object(workspace_api, "get_workspace_generation_row", side_effect=lambda _, key: rows.get(key)),
            patch.object(workspace_api, "_insert_workspace_generation", side_effect=store),
            patch.object(workspace_api, "ensure_user_row"),
            patch.object(workspace_api, "get_balance", return_value=100),
            patch.object(workspace_api, "charge_seedance25_once", return_value={"charged": True}) as debit,
            patch.object(workspace_api, "enqueue_reliable_job", new_callable=AsyncMock) as enqueue,
        ):
            for quality, expected in (("720p", 13), ("1080p", 18), ("4k", 31)):
                model = f"seedance26-{quality}"
                fields = {
                    "provider": "seedance25", "model": model, "mode": "text_to_video",
                    "duration": "5", "resolution": quality, "prompt": "Test paper boat",
                    "client_request_id": f"fixture-{model}", "max_tokens": str(expected),
                }
                first = await workspace_api.workspace_video_run(FakeRequest(fields), user)
                self.assertEqual(first["cost_tokens"], expected)
                self.assertEqual(debit.call_args.args[1], expected)
                job = enqueue.await_args.args[0]
                self.assertEqual((job["model"], job["resolution"], job["seedance_backend"]), (model, quality, "toapis"))
                repeated = await workspace_api.workspace_video_run(FakeRequest(fields), user)
                self.assertEqual(repeated["generation_id"], first["generation_id"])
                self.assertEqual(repeated["cost_tokens"], 0)
        self.assertEqual(debit.call_count, 3)
        self.assertEqual(enqueue.await_count, 3)


class Seedance25MediaReferenceTests(unittest.TestCase):
    def test_mp4_reference_is_probed_and_strict_metadata_validated(self):
        self.assertIsNotNone(shutil.which("ffmpeg"), "ffmpeg must be installed for media-reference tests")
        self.assertIsNotNone(shutil.which("ffprobe"), "ffprobe must be installed for media-reference tests")

        with tempfile.TemporaryDirectory() as temp_dir:
            mp4_path = Path(temp_dir) / "seedance-reference.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=black:s=640x640:r=24:d=2.5",
                    "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(mp4_path),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            raw = mp4_path.read_bytes()
            prepared, ext, duration = web_workspace_api._prepare_seedance_video_file(
                SimpleNamespace(filename="reference.mp4", content_type="video/mp4"),
                raw,
                max_duration_sec=30,
                min_duration_sec=2,
                mp4_only=True,
                max_upload_bytes=10 * 1024 * 1024,
                strict_seedance25_media=True,
            )

        self.assertEqual(prepared, raw)
        self.assertEqual(ext, "mp4")
        self.assertGreaterEqual(duration, 2.0)
        self.assertLessEqual(duration, 30.0)

    def test_wav_reference_is_probed_and_normalized_to_mp3(self):
        self.assertIsNotNone(shutil.which("ffmpeg"), "ffmpeg must be installed for media-reference tests")
        self.assertIsNotNone(shutil.which("ffprobe"), "ffprobe must be installed for media-reference tests")

        with tempfile.TemporaryDirectory() as temp_dir:
            wav_path = Path(temp_dir) / "seedance-reference.wav"
            subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=2.5",
                    "-c:a", "pcm_s16le", str(wav_path),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            raw = wav_path.read_bytes()
            prepared, ext, duration = web_workspace_api._prepare_seedance_audio_file(
                SimpleNamespace(filename="reference.wav", content_type="audio/wav"),
                raw,
                max_duration_sec=30,
                min_duration_sec=2,
                strict_mp3_wav=True,
                max_upload_bytes=15 * 1024 * 1024,
            )

        self.assertEqual(ext, "mp3")
        self.assertGreater(len(prepared), 1000)
        self.assertGreaterEqual(duration, 2.0)
        self.assertLessEqual(duration, 30.0)



class _Seedance25GateRequest:
    async def form(self):
        return {
            "provider": "seedance25",
            "model": "seedance25-720p",
            "mode": "text_to_video",
            "prompt": "must remain blocked",
        }


class Seedance25WorkspaceLaunchGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_workspace_launch_is_rejected_before_billing_or_enqueue(self):
        self.assertFalse(workspace_api.SEEDANCE25_WORKSPACE_GENERATION_ENABLED)

        with (
            patch.object(workspace_api, "add_tokens") as debit,
            patch.object(workspace_api, "_workspace_video_charge_spec") as price,
            patch.object(workspace_api, "enqueue_job") as enqueue,
        ):
            with self.assertRaises(HTTPException) as raised:
                await workspace_api.workspace_video_run(
                    _Seedance25GateRequest(), {"telegram_user_id": 123}
                )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("Tokens were not charged", raised.exception.detail)
        debit.assert_not_called()
        price.assert_not_called()
        enqueue.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class Seedance25WorkspaceExplicitOptInTests(unittest.TestCase):
    def test_only_explicit_one_enables_workspace_generation(self):
        import os
        from unittest.mock import patch

        key = "SEEDANCE25_WORKSPACE_GENERATION_ENABLED"
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(workspace_api._seedance25_workspace_generation_enabled())
        for value in ("", "0", "false", "true", "yes", "unexpected"):
            with self.subTest(value=value), patch.dict(os.environ, {key: value}):
                self.assertFalse(workspace_api._seedance25_workspace_generation_enabled())
        with patch.dict(os.environ, {key: "1"}):
            self.assertTrue(workspace_api._seedance25_workspace_generation_enabled())
