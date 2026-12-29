"""Offline behavioral contracts for history list/detail compatibility."""
import ast
import asyncio
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from typing import Any, Dict, Optional

SOURCE = Path(__file__).resolve().parents[1] / "app" / "routers" / "web_workspace_api.py"
FUNCTIONS = {n.name: n for n in ast.parse(SOURCE.read_text(encoding="utf-8")).body
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
USER = {"telegram_user_id": 123}


class HistoryCompatibility(unittest.TestCase):
    def setUp(self):
        self.row = {
            "id": "fixture", "user_id": "123", "provider": "fixture", "model": "fixture",
            "status": "completed", "prompt": "synthetic", "text": "synthetic",
            "storage_path": "private/file", "provider_video_url": "https://example.invalid/expired",
            "image_urls_json": '["https://example.invalid/after", "https://example.invalid/second"]',
            "before_image_url": "https://example.invalid/before", "compare_mode": True,
            "available_actions_json": '{"variation": true}', "error_message": "fixture error",
            "voice_id": "voice", "voice_name": "Voice", "audio_url": "https://example.invalid/audio",
            "created_at": "2026-01-01", "updated_at": "2026-01-02",
        }
        self.sign = Mock(return_value={"video_url": "https://example.invalid/signed",
                                      "download_url": "https://example.invalid/signed",
                                      "signed_url": "https://example.invalid/signed"})
        self.db = Mock()
        chain = self.db.table.return_value
        for method in ("select", "eq", "is_", "order", "range", "limit"):
            getattr(chain, method).return_value = chain
        chain.execute.return_value = types.SimpleNamespace(data=[self.row])
        self.services = types.ModuleType("app.services")
        self.services.kling4_service = types.SimpleNamespace(
            workspace_history_page=Mock(return_value=None), workspace_job=Mock(return_value=None),
            workspace_history_item=Mock(return_value={"id": "kling4", "video_url": "kling4-url"}))
        self.modules = patch.dict(sys.modules, {"app": types.ModuleType("app"), "app.services": self.services})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.ns = dict(Any=Any, Dict=Dict, Optional=Optional, json=json, asyncio=asyncio,
                       supabase=self.db, Depends=lambda fn: None, get_current_workspace_user=lambda: None,
                       HTTPException=RuntimeError, TTSGenerateIn=object, _WORKSPACE_VIDEO_GENERATIONS_TABLE="video",
                       _WORKSPACE_IMAGE_GENERATIONS_TABLE="image", _WORKSPACE_VOICE_GENERATIONS_TABLE="voice",
                       _build_workspace_video_access_urls=self.sign,
                       normalize_midjourney_speed_mode=lambda value, default, model: default)
        names = ["_first_nonempty", "_workspace_json_field", "_workspace_boolish", "_workspace_speed_mode",
                 "_serialize_workspace_generation", "_serialize_workspace_image_generation",
                 "_serialize_workspace_image_history_card", "_serialize_workspace_voice_generation",
                 "_serialize_workspace_voice_history_card", "workspace_history", "workspace_history_item",
                 "workspace_image_history", "workspace_image_history_item", "workspace_tts_history",
                 "workspace_tts_history_item", "workspace_tts_run"]
        for name in names:
            node = FUNCTIONS[name]
            node.decorator_list = []
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), "exec"), self.ns)

    def call(self, endpoint, **params):
        return asyncio.run(self.ns[endpoint](user=USER, **params))

    def test_video_legacy_default_and_compact_list(self):
        legacy = self.call("workspace_history")["items"][0]
        self.assertEqual(legacy["video_url"], "https://example.invalid/signed")
        self.sign.assert_called_once()
        self.sign.reset_mock()
        compact = self.call("workspace_history", compact=True)["items"][0]
        self.sign.assert_not_called()
        self.assertIsNone(compact["signed_url"])
        self.assertEqual(compact["id"], self.row["id"])
        detail = self.call("workspace_history_item", generation_id="fixture")["item"]
        self.assertEqual(detail["video_url"], legacy["video_url"])
        self.sign.assert_called_once()

    def test_video_combined_kling4_list_keeps_special_items(self):
        self.services.kling4_service.workspace_history_page.return_value = [self.row, {"_kling4": True}]
        compact = self.call("workspace_history", compact=True)
        self.sign.assert_not_called()
        self.assertEqual(compact["count"], 2)
        self.assertEqual(compact["items"][1]["video_url"], "kling4-url")
        self.call("workspace_history")
        self.sign.assert_called_once()

    def test_image_legacy_or_detail_keeps_settings_and_actions(self):
        legacy = self.call("workspace_image_history")["items"][0]
        card = self.call("workspace_image_history", compact=True)["items"][0]
        detail = self.call("workspace_image_history_item", generation_id="fixture")["item"]
        self.assertEqual(legacy, detail)
        self.assertEqual(detail["available_actions"], {"variation": True})
        self.assertEqual(len(detail["image_urls"]), 2)
        self.assertNotIn("available_actions", card)
        for key in ("id", "image_url", "before_image_url", "after_image_url", "compare_mode",
                    "error_message", "updated_at", "model", "prompt", "status"):
            self.assertEqual(card[key], detail[key])
        self.assertLess(len(json.dumps(card)), len(json.dumps(detail)))

    def test_voice_legacy_or_detail_keeps_all_fields(self):
        legacy = self.call("workspace_tts_history")["items"][0]
        card = self.call("workspace_tts_history", compact=True)["items"][0]
        detail = self.call("workspace_tts_history_item", generation_id="fixture")["item"]
        self.assertEqual(legacy, detail)
        self.assertNotIn("storage_path", card)
        for key in ("id", "audio_url", "download_url", "voice_id", "voice_name", "model",
                    "text", "status", "error_message", "created_at", "completed_at"):
            self.assertEqual(card[key], detail[key])
        self.assertLess(len(json.dumps(card)), len(json.dumps(detail)))

    def test_voice_submission_keeps_legacy_browser_format_compatible(self):
        insert_generation = Mock(return_value="fixture")
        enqueue_job = AsyncMock()
        self.ns.update(
            ALLOWED_VOICE_IDS={"voice"},
            ALLOWED_VOICES=[{"voice_id": "voice", "name": "Voice"}],
            _WORKSPACE_TTS_ALLOWED_MODELS={"eleven_multilingual_v2"},
            _WORKSPACE_TTS_ALLOWED_FORMATS={"mp3_44100_128"},
            _workspace_consume_free_tts=Mock(return_value=None),
            _utc_now_iso=lambda: "2026-01-01",
            _insert_workspace_voice_generation=insert_generation,
            enqueue_job=enqueue_job,
            uuid4=lambda: types.SimpleNamespace(hex="job"),
            WORKSPACE_MEDIA_QUEUE_NAME="workspace_media",
        )
        fields = dict(text="Example", voice_id="voice", model_id="eleven_multilingual_v2")
        current = types.SimpleNamespace(
            **fields,
            output_format="mp3_44100_128",
            model_dump=lambda: {**fields, "output_format": "mp3_44100_128"},
        )
        copy = Mock(return_value=current)
        legacy = types.SimpleNamespace(**fields, output_format="mp3_44100_192", model_copy=copy)

        for payload in (legacy, current):
            with self.subTest(requested_format=payload.output_format):
                result = self.call("workspace_tts_run", payload=payload)
                self.assertEqual(result["output_format"], "mp3_44100_128")
                self.assertEqual(insert_generation.call_args.args[0]["output_format"], "mp3_44100_128")
                self.assertEqual(enqueue_job.await_args.args[0]["payload"]["output_format"], "mp3_44100_128")
        copy.assert_called_once_with(update={"output_format": "mp3_44100_128"})
        self.assertEqual(enqueue_job.await_count, 2)


if __name__ == "__main__":
    unittest.main()
