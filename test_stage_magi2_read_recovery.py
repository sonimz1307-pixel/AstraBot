"""Offline regression checks for the MAGI-2 submit path."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import HTTPException
from starlette.datastructures import FormData

import magi2_workspace as workspace


class GenerationLookupTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.lookup = Mock()
        self.insert = Mock()
        self.enqueue = AsyncMock()
        self.replay = Mock(return_value={"idempotent_replay": True})
        router = SimpleNamespace(
            supabase=object(), get_workspace_generation_row=self.lookup,
            _insert_workspace_generation=self.insert, _normalize_workspace_video_client_request_id=str,
            _parse_form_bool=bool, _workspace_video_idempotent_replay=self.replay,
        )
        self.enterContext(patch("app.routers.web_workspace_api", router, create=True))
        self.enterContext(patch.object(workspace, "enabled", return_value=True))
        self.enterContext(patch.object(workspace.transport, "enqueue", self.enqueue))
        self.form = FormData({"model": "magi-2", "duration": "5", "max_tokens": "100",
                              "prompt": "stage robot", "mode": "text_to_video",
                              "client_request_id": "synthetic-callback"})

    async def test_temporary_failure(self):
        self.lookup.side_effect = [httpx.ReadError("EAGAIN"), None]
        await workspace.submit(self.form, 4242)
        self.assertEqual(self.lookup.call_args_list[0], self.lookup.call_args_list[1])
        self.insert.assert_called_once()
        self.enqueue.assert_awaited_once()

    async def test_already_accepted(self):
        self.lookup.side_effect = [httpx.ReadError("EAGAIN"), {"status": "completed"}]
        self.assertEqual(await workspace.submit(self.form, 4242), {"idempotent_replay": True})
        self.insert.assert_not_called()
        self.enqueue.assert_not_awaited()

    async def test_persistent_failure(self):
        self.lookup.side_effect = httpx.ReadError("EAGAIN")
        with self.assertRaises(HTTPException) as error:
            await workspace.submit(self.form, 4242)
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(self.lookup.call_count, 3)
        self.insert.assert_not_called()
        self.enqueue.assert_not_awaited()
