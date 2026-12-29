import ast
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch


class SeedanceRestartDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_restart_delivers_existing_task_and_retries_unconfirmed_delivery(self):
        source = Path(__file__).resolve().parents[1] / "worker_gen.py"
        names = {"_seedance_recovery_prefix", "_seedance_delivery_lock_key", "recover_seedance_deliveries"}
        functions = [node for node in ast.parse(source.read_text(encoding="utf-8")).body
                     if getattr(node, "name", None) in names]
        key = "nabex:gen:seedance-kie-delivery:existing"
        records = {key: json.dumps({"task_id": "existing", "chat_id": 42})}

        async def scan_iter(match):
            for item in list(records):
                yield item

        async def delete(item):
            records.pop(item)

        redis = SimpleNamespace(
            scan_iter=scan_iter, get=AsyncMock(side_effect=records.get), delete=delete,
            lock=lambda *args, **kwargs: SimpleNamespace(acquire=AsyncMock(return_value=True), release=AsyncMock()),
        )
        url = "https://example.invalid/video.mp4"
        resume = AsyncMock(return_value=url)
        video = AsyncMock(side_effect=[RuntimeError("upload failed"), None])
        link = AsyncMock(return_value=None)
        bindings = dict(asyncio=asyncio, json=json, GEN_QUEUE_NAME="gen",
                        get_redis=AsyncMock(return_value=redis),
                        workspace_storage_public_url=lambda value: value,
                        tg_send_video_from_url=video, tg_send_message=link)
        exec(compile(ast.Module(body=functions, type_ignores=[]), str(source), "exec"), bindings)
        sweep = bindings["recover_seedance_deliveries"]
        kie = SimpleNamespace(SeedanceKieTaskFailed=type("TaskFailed", (Exception,), {}),
                              resume_seedance_kie_task=resume)
        with patch.dict(sys.modules, {"seedance_kie": kie}):
            await sweep()
            self.assertIn(key, records)
            link.assert_awaited_once_with(42, url)
            await sweep()
            self.assertNotIn(key, records)
            await sweep()
        self.assertEqual(resume.await_count, 2)
        resume.assert_awaited_with("existing")
        video.assert_awaited_with(42, url)
