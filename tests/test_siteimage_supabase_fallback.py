import asyncio
import os
import runpy
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx


class SiteImageFallbackTests(unittest.TestCase):
    def test_worker_uploads_image_once_and_returns_public_url(self):
        primary = "https://192.0.2.3"
        public = "https://storage.example"
        image = b"siteimage-output-fixture"
        attempts, bodies = [], []

        def send(transport, request):
            attempts.append((request.method, str(request.url)))
            if request.url.host == "192.0.2.3":
                raise httpx.ConnectTimeout("connect")
            bodies.append(request.read())
            return httpx.Response(200, json={"Key": "Kling/results/image.png"})

        def check_before_consuming_queues(main):
            main.close()
            import kling_flow

            with patch.multiple(kling_flow, SUPABASE_URL=primary, SUPABASE_SERVICE_KEY="example.service.key",
                                SUPABASE_BUCKET="Kling"):
                result = kling_flow.upload_bytes_to_supabase("results/image.png", image, "image/png")
            url = urlsplit(result)
            self.assertEqual((url.hostname, url.path), ("storage.example", "/storage/v1/object/public/Kling/results/image.png"))

        env = {
            "NO_PROXY": "*",
            "no_proxy": "*",
            "SUPABASE_URL": primary,
            "SUPABASE_SERVICE_KEY": "",
            "WORKSPACE_STORAGE_PUBLIC_URL": public,
            "SITEIMAGE_SUPABASE_FALLBACK_URL": public,
        }
        with patch.dict(os.environ, env), patch.object(httpx.HTTPTransport, "handle_request", send), \
                patch.object(asyncio, "run", side_effect=check_before_consuming_queues):
            runpy.run_module("worker_workspace_image", run_name="__main__")

        path = "/storage/v1/object/Kling/results/image.png"
        self.assertEqual(attempts, [("POST", primary + path), ("POST", public + path)])
        self.assertEqual(len(bodies), 1)
        self.assertEqual(bodies[0].count(image), 1)
