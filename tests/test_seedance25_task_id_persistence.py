import asyncio
import importlib
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

# The callback helper is pure async logic. Stub provider/worker dependencies so
# this focused unit test does not require network-client or Supabase packages.
_httpx_stub = types.ModuleType("httpx")
_kling_flow_stub = types.ModuleType("kling_flow")
_kling_flow_stub.KlingFlowError = type("KlingFlowError", (Exception,), {})
_kling_flow_stub.upload_bytes_to_supabase = lambda *args, **kwargs: None
with patch.dict(sys.modules, {"httpx": _httpx_stub, "kling_flow": _kling_flow_stub}):
    _notify_task_id = importlib.import_module("seedance_25_kie")._notify_task_id


class Seedance25TaskIdPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_callback_until_persistence_succeeds(self):
        attempts = []

        def persist(task_id):
            attempts.append(task_id)
            if len(attempts) < 3:
                raise OSError("temporary persistence outage")

        with patch("seedance_25_kie.asyncio.sleep", new=AsyncMock()) as sleep:
            await _notify_task_id(persist, "kie-task-123")

        self.assertEqual(attempts, ["kie-task-123"] * 3)
        self.assertEqual(sleep.await_count, 2)

    async def test_awaits_async_persistence_callback(self):
        persist = AsyncMock()
        await _notify_task_id(persist, "kie-task-456")
        persist.assert_awaited_once_with("kie-task-456")

    async def test_cancellation_is_not_swallowed_or_retried(self):
        attempts = []

        def persist(task_id):
            attempts.append(task_id)
            raise asyncio.CancelledError()

        with patch("seedance_25_kie.asyncio.sleep", new=AsyncMock()) as sleep:
            with self.assertRaises(asyncio.CancelledError):
                await _notify_task_id(persist, "kie-task-cancel")

        self.assertEqual(attempts, ["kie-task-cancel"])
        sleep.assert_not_awaited()

    async def test_missing_callback_is_a_noop(self):
        await _notify_task_id(None, "kie-task-no-callback")


if __name__ == "__main__":
    unittest.main()
