"""Offline staging regression for website pricing, queue validation and debit."""
import os
import subprocess
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from starlette.datastructures import FormData, Headers, UploadFile

import magi2_workspace as workspace


class ReferencePricing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.rows = {}
        self.router = SimpleNamespace(
            supabase=object(),
            _parse_form_bool=bool,
            _normalize_workspace_video_client_request_id=str,
            get_workspace_generation_row=lambda uid, key: self.rows.get(key),
            _insert_workspace_generation=lambda row: self.rows.update({row["id"]: row}),
        )
        self.enterContext(patch("app.routers.web_workspace_api", self.router, create=True))
        self.enterContext(patch.dict(os.environ, {"NABEX_MAGI25_ENABLED": "1",
                                                  "TOAPIS_MAGI25_KEY": "offline-test"}))
        self.enqueue = self.enterContext(patch.object(workspace.transport, "enqueue", new_callable=AsyncMock))
        self.generate = self.enterContext(patch.object(workspace.transport, "run", new_callable=AsyncMock))
        self.enterContext(patch.object(workspace, "_archive_exact_video", new_callable=AsyncMock))
        self.ledger = self.enterContext(patch.object(workspace, "_settle", Mock(return_value="charged")))
        self.enterContext(patch.object(workspace, "_upload_media", AsyncMock(return_value="https://example.org/ref.mp4")))

    async def submit(self, reference, price):
        fields = [("model", "magi-2.5"), ("duration", "5"), ("max_tokens", str(price)),
                  ("prompt", "NABEX MAGI25 ROBOT"), ("client_request_id", "synthetic"),
                  ("mode", "omni_reference" if reference else "text_to_video")]
        if reference:
            with TemporaryDirectory() as tmp:
                path = Path(tmp) / "reference.mp4"
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                                "color=size=16x16:rate=1", "-t", "5", "-c:v", "mpeg4", str(path)],
                               check=True, timeout=20)
                fields.append(("reference_videos", UploadFile(BytesIO(path.read_bytes()), filename=path.name,
                              headers=Headers({"content-type": "video/mp4"}))))
        return await workspace.submit(FormData(fields), 4242)

    async def check_debit(self, reference, price):
        result = await self.submit(reference, price)
        self.assertEqual(result["cost_tokens"], price)
        job = self.enqueue.await_args.args[0]
        self.assertEqual(job["request"].get("reference_ms", 0), 5000 if reference else 0)
        await workspace.process(job)
        self.assertEqual(self.ledger.call_count, 1)
        self.assertEqual(self.ledger.call_args.args[3], price)
        self.assertEqual(self.ledger.call_args.args[-1], "charge")
        self.generate.assert_awaited_once()

    async def test_no_reference_debits_7(self):
        await self.check_debit(False, 7)

    async def test_five_second_reference_debits_12(self):
        await self.check_debit(True, 12)

    async def test_stale_seven_token_quote_rejected_before_queue(self):
        with self.assertRaises(HTTPException) as error:
            await self.submit(True, 7)
        self.assertEqual(error.exception.status_code, 422)
        self.assertIn("12 ток.", error.exception.detail)
        self.enqueue.assert_not_awaited()
        self.ledger.assert_not_called()
