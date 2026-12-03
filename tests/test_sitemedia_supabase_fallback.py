import asyncio
import os
import runpy
import unittest
from unittest.mock import patch

import httpx


class SiteMediaFallbackTests(unittest.TestCase):
    def test_worker_retries_its_signed_storage_download_only(self):
        primary = "https://192.0.2.3"
        public = "https://storage.example"
        path = "/storage/v1/object/sign/workspace-videos/a%2Fb?token=a%2Bb%3D"
        provider = "https://provider.example/result"
        calls = []

        async def send(transport, request):
            calls.append(str(request.url))
            if request.url.host != "storage.example":
                raise httpx.ConnectTimeout("connect")
            return httpx.Response(200, content=b"frame")

        async def download():
            from app.services.workspace_worker_jobs import _download_bytes

            self.assertEqual(await _download_bytes(public + path), b"frame")
            with self.assertRaises(httpx.ConnectTimeout):
                await _download_bytes(provider)

        run = asyncio.run

        def check_before_consuming_queues(main):
            main.close()
            return run(download())

        env = {
            "NO_PROXY": "*",
            "no_proxy": "*",
            "SUPABASE_URL": primary,
            "SUPABASE_SERVICE_KEY": "",
            "WORKSPACE_STORAGE_PUBLIC_URL": public,
            "SITEMEDIA_SUPABASE_FALLBACK_URL": public,
        }
        with patch.dict(os.environ, env), patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send), \
                patch.object(asyncio, "run", side_effect=check_before_consuming_queues):
            runpy.run_module("worker_workspace_media", run_name="__main__")

        self.assertEqual(calls, [primary + path, public + path, provider])
