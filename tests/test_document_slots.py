import ast
import unittest
from pathlib import Path
from unittest.mock import Mock

from app.services.dl2k_body import sends_original_document


class DocumentTests(unittest.IsolatedAsyncioTestCase):
    async def test_registration_matches_telegram_delivery(self):
        for worker in ("worker_gen.py", "worker_workspace_image.py"):
            src = (Path(__file__).resolve().parents[1] / worker).read_text(encoding="utf8")
            names = {"register_dl2k_slot", "_detect_image_ext_from_bytes"}
            nodes = [n for n in ast.parse(src).body if getattr(n, "name", "") in names]
            build = Mock(side_effect=RuntimeError("photo requires registration"))
            scope = dict(MAIN_INTERNAL_URL="offline", INTERNAL_API_KEY="", dl2k_body=build,
                         sends_original_document=sends_original_document)
            module = ast.Module([ast.parse("from __future__ import annotations").body[0], *nodes], [])
            exec(compile(module, worker, "exec"), scope)
            register = scope["register_dl2k_slot"]
            jpeg = b"\xff\xd8\xff"
            for data in (b"\x89PNG\r\n\x1a\n", b"RIFF1234WEBP", jpeg.ljust(9_500_001)):
                self.assertIsNone(await register(1, 2, data))
            build.assert_not_called()
            for data in (jpeg, jpeg.ljust(9_500_000), b"unknown"):
                with self.assertRaisesRegex(RuntimeError, "photo requires registration"):
                    await register(1, 2, data)
