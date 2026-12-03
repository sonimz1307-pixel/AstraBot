import asyncio
import os
import runpy
import unittest
from unittest.mock import AsyncMock, patch

import httpx

import chat_attachment_storage as storage


DIRECT = "https://192.0.2.3"
PUBLIC = "https://storage.example"
SUFFIX = "/storage/v1/object/sign/workspace-videos/a%2Fb%20c?token=a%2Bb%3D"
ENV = {"NO_PROXY": "*", "no_proxy": "*", "SUPABASE_URL": DIRECT,
       "WORKSPACE_STORAGE_PUBLIC_URL": PUBLIC, "CHAT_SUPABASE_FALLBACK_URL": PUBLIC}


class ChatStorageRoutingTests(unittest.TestCase):
    def test_worker_retries_attachment_upload_and_publishes_signed_link(self):
        attempts, bodies = [], []
        run = asyncio.run

        async def send(transport, request):
            attempts.append((request.method, request.url.host))
            if request.method == "PUT":
                if request.url.host == "192.0.2.3":
                    raise httpx.ConnectTimeout("connect")
                bodies.append(await request.aread())
                return httpx.Response(200)
            return httpx.Response(200, json={"signedURL": SUFFIX.removeprefix("/storage/v1")})

        def verify(main):
            main.close()
            attachment = run(storage.upload_chat_attachment_bytes(
                b"chat image", filename="image.png", user_id=1, job_id="probe",
            ))
            self.assertEqual(attachment["storage_url"], PUBLIC + SUFFIX)

        with patch.dict(os.environ, ENV), patch.multiple(storage, SUPABASE_URL=DIRECT, SUPABASE_SERVICE_KEY="example"), \
                patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send), patch.object(asyncio, "run", verify):
            runpy.run_module("worker_chat", run_name="__main__")

        self.assertEqual(attempts, [("PUT", "192.0.2.3"), ("PUT", "storage.example"), ("POST", "192.0.2.3")])
        self.assertEqual(bodies, [b"chat image"])

    def test_public_and_stored_links_keep_their_path_and_signature(self):
        import worker_chat

        external = "https://provider.example/file?sig=abc"
        with patch.dict(os.environ, ENV), patch.multiple(storage, SUPABASE_URL=DIRECT, SUPABASE_SERVICE_KEY="example"):
            self.assertEqual(storage.public_object_url("files", "space +.txt"),
                             PUBLIC + "/storage/v1/object/public/files/space%20%2B.txt")
            for value, expected in ((SUFFIX, PUBLIC + SUFFIX), (DIRECT + SUFFIX, PUBLIC + SUFFIX),
                                    (PUBLIC + SUFFIX, PUBLIC + SUFFIX), (external, external)):
                response = httpx.Response(200, json={"signedUrl": value})
                with self.subTest(value=value), patch.object(httpx.AsyncHTTPTransport, "handle_async_request",
                                                               new=AsyncMock(return_value=response)):
                    self.assertEqual(asyncio.run(storage.create_signed_url("files", "path")), expected)

            refs = [{"storage_path": "old/path", "storage_url": DIRECT + SUFFIX}, {"storage_url": external}]
            with patch.object(worker_chat, "create_signed_url", new=AsyncMock(return_value="")):
                self.assertEqual(asyncio.run(worker_chat._workspace_gpt_image_urls({"image_storage_refs": refs})),
                                 [PUBLIC + SUFFIX, external])
