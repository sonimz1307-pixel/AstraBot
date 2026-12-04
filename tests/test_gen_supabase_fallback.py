import os
import unittest
from unittest.mock import patch

import httpx

import worker_gen as worker


class GenStorageTests(unittest.TestCase):
    def test_seedance_reference_uses_fallback_and_keeps_a_public_url(self):
        primary = "https://192.0.2.3"
        public = "https://storage.example"
        frame = b"reference frame"
        attempts = []

        async def send(transport, request):
            attempts.append((request.method, str(request.url)))
            if request.method == "GET":
                return httpx.Response(200, content=frame)
            if request.url.host == "192.0.2.3":
                raise httpx.ConnectTimeout("connect")
            self.assertEqual(await request.aread(), frame)
            return httpx.Response(200)

        async def check():
            ref = await worker.supabase_upload_public_bytes(frame, ext="png")
            path = httpx.URL(ref).path
            self.assertRegex(path, r"^/storage/v1/object/public/seedance-refs/refs/[0-9a-f]{32}\.png$")
            self.assertEqual(ref, public + path)
            self.assertEqual(await worker.http_get_bytes(ref), frame)
            upload_path = path.replace("/object/public/", "/object/", 1)
            self.assertEqual(attempts, [
                ("PUT", primary + upload_path),
                ("PUT", public + upload_path),
                ("GET", primary + path),
            ])

        env = {
            "SUPABASE_URL": primary,
            "WORKSPACE_STORAGE_PUBLIC_URL": public,
            "GEN_SUPABASE_FALLBACK_URL": public,
            "NO_PROXY": "*",
            "no_proxy": "*",
        }
        with (
            patch.dict(os.environ, env),
            patch.multiple(worker, SUPABASE_URL=primary, SUPABASE_SERVICE_KEY="test",
                           SEEDANCE_REF_BUCKET="seedance-refs", SEEDANCE_REF_PREFIX="refs", worker_loop=check),
            patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
        ):
            worker.main()
