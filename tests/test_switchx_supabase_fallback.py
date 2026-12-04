import os
import unittest
from unittest.mock import patch

import httpx

import worker_switchx as worker


class SwitchXStorageTests(unittest.TestCase):
    def test_topaz_upload_falls_back_and_its_public_link_downloads_directly(self):
        primary = "https://192.0.2.3"
        public = "https://storage.example"
        payload = b"test image"
        attempts = []

        async def send(transport, request):
            attempts.append((request.method, str(request.url)))
            if request.method == "PUT":
                if request.url.host == "192.0.2.3":
                    raise httpx.ConnectTimeout("connect")
                self.assertEqual(await request.aread(), payload)
                return httpx.Response(200)
            return httpx.Response(200, content=payload)

        async def check():
            link = await worker.supabase_upload_public_bytes(payload, ext="jpg", prefix="inputs", bucket="topaz-io")
            path = httpx.URL(link).path
            self.assertRegex(path, r"^/storage/v1/object/public/topaz-io/inputs/[0-9a-f]{32}\.jpg$")
            self.assertEqual(link, public + path)
            self.assertEqual(await worker.http_get_bytes(link), payload)
            upload_path = path.replace("/object/public/", "/object/", 1)
            self.assertEqual(attempts, [
                ("PUT", primary + upload_path),
                ("PUT", public + upload_path),
                ("GET", primary + path),
            ])

        env = {
            "SUPABASE_URL": primary,
            "WORKSPACE_STORAGE_PUBLIC_URL": public,
            "SWITCHX_SUPABASE_FALLBACK_URL": public,
            "REDIS_URL": "redis://localhost",
            "NO_PROXY": "*",
            "no_proxy": "*",
        }
        with (
            patch.dict(os.environ, env),
            patch.multiple(worker, SUPABASE_URL=primary, SUPABASE_SERVICE_KEY="test", worker_loop=check),
            patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
        ):
            worker.main()
