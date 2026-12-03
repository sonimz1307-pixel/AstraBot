import os
import unittest
from unittest.mock import patch

import httpcore
import httpx
from supabase import create_client

from app.services.redactor_supabase_fallback import redactor_supabase_fallback


DIRECT = "https://192.0.2.3"
FALLBACK = "https://storage.example"


def http_reply(body):
    return (b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\n"
            + b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)


class SupabaseFallbackTests(unittest.TestCase):
    def test_sdk_rpc_and_storage_download_retry_only_the_connection(self):
        connections, writes, tls_names = [], [], []
        bodies = iter([b'[{"ok":true}]', b"video"])

        class Stream(httpcore.MockStream):
            def start_tls(self, ssl_context, server_hostname=None, timeout=None):
                tls_names.append(server_hostname)
                return self

            def write(self, buffer, timeout=None):
                writes.append(buffer)

        def connect(host, port, timeout, **kwargs):
            connections.append((host, timeout))
            if host == "192.0.2.3":
                raise httpcore.ConnectTimeout()
            return Stream([http_reply(next(bodies))])

        with patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}), \
                patch.object(httpcore.SyncBackend, "connect_tcp", side_effect=connect), \
                redactor_supabase_fallback(DIRECT, FALLBACK):
            sdk = create_client(DIRECT, "example.service.key")
            self.assertEqual(sdk.rpc("heartbeat", {"worker": "unit"}).execute().data, [{"ok": True}])
            self.assertEqual(sdk.storage.from_("workspace-videos").download("sample.mp4"), b"video")

        self.assertEqual(connections, [("192.0.2.3", 4), ("storage.example", 4)] * 2)
        self.assertEqual(tls_names, ["storage.example"] * 2)
        wire = b"".join(writes).lower()
        self.assertIn(b"post /rest/v1/rpc/heartbeat ", wire)
        self.assertIn(b"get /storage/v1/object/workspace-videos/sample.mp4 ", wire)
        self.assertEqual(wire.count(b"host: storage.example"), 2)
        self.assertEqual(wire.count(b"authorization: bearer example.service.key"), 2)
        self.assertEqual(wire.count(b'"unit"'), 1)

    def test_response_or_ambiguous_error_never_replays_rpc(self):
        for outcome in (httpx.Response(200), httpx.Response(503), httpx.ReadTimeout("read"),
                        httpx.WriteTimeout("write"), httpx.PoolTimeout("pool"), httpx.ConnectError("TLS")):
            with self.subTest(outcome=outcome), \
                    patch.object(httpx.HTTPTransport, "handle_request", side_effect=[outcome]) as send, \
                    redactor_supabase_fallback(DIRECT, FALLBACK), httpx.Client(trust_env=False) as client:
                if isinstance(outcome, Exception):
                    with self.assertRaises(type(outcome)):
                        client.post(DIRECT + "/rest/v1/rpc/claim", json={})
                else:
                    self.assertEqual(client.post(DIRECT + "/rest/v1/rpc/claim", json={}).status_code,
                                     outcome.status_code)
                self.assertEqual(send.call_count, 1)

    def test_timeout_from_upload_body_after_headers_never_replays(self):
        def body():
            yield b"first chunk"
            raise httpx.ConnectTimeout("input stream timed out")

        with patch.object(httpcore.SyncBackend, "connect_tcp", return_value=httpcore.MockStream([])) as connect, \
                redactor_supabase_fallback(DIRECT, FALLBACK), httpx.Client(trust_env=False) as client:
            with self.assertRaisesRegex(httpx.ConnectTimeout, "input stream"):
                client.put(DIRECT + "/storage/v1/object/b/path", content=body())
            self.assertEqual(connect.call_count, 1)

    def test_scope_and_single_retry(self):
        for url, hosts in [
            (DIRECT + "/rest/v1/table", ["192.0.2.3", "storage.example"]),
            ("https://provider.example/rest/v1/tasks", ["provider.example"]),
            (FALLBACK + "/storage/v1/object/result", ["storage.example"]),
            (DIRECT + "/rest/v10/other", ["192.0.2.3"]),
            (DIRECT + ":9443/storage/v1/object/b/file", ["192.0.2.3"]),
            ("http://192.0.2.3/rest/v1/table", ["192.0.2.3"]),
        ]:
            with self.subTest(url=url), patch.object(httpcore.SyncBackend, "connect_tcp",
                    side_effect=httpcore.ConnectTimeout) as connect, \
                    redactor_supabase_fallback(DIRECT, FALLBACK), httpx.Client(trust_env=False) as client:
                with self.assertRaises(httpx.ConnectTimeout):
                    client.get(url)
                self.assertEqual([call.kwargs["host"] for call in connect.call_args_list], hosts)

    def test_disabled_or_invalid_configuration(self):
        original = httpx.HTTPTransport.handle_request
        with redactor_supabase_fallback(DIRECT, ""):
            self.assertIs(httpx.HTTPTransport.handle_request, original)
        for fallback in (DIRECT, "http://storage.example", FALLBACK + "/api", "https://user@storage.example"):
            with self.subTest(fallback=fallback), self.assertRaises(ValueError), redactor_supabase_fallback(DIRECT, fallback):
                self.fail("invalid origin was accepted")


class AsyncStorageTests(unittest.IsolatedAsyncioTestCase):
    async def test_signed_url_and_stream_through_alternate_origin(self):
        attempts, received, traces = [], [], []
        async def trace(event, info):
            traces.append(event)

        async def send(transport, request):
            attempts.append(request)
            if request.url.host == "192.0.2.3":
                await request.extensions["trace"]("connection.connect_tcp.failed", {})
                raise httpx.ConnectTimeout("connect")
            received.append(await request.aread())
            return httpx.Response(200)

        async def body():
            yield b"part 1"
            yield b"part 2"

        target = "/storage/v1/object/sign/b/a%2Fb%20c?token=a%2Bb%3D"
        timeout = httpx.Timeout(connect=2, pool=5, read=300, write=900)
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send), \
                redactor_supabase_fallback(DIRECT, FALLBACK):
            async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
                response = await client.put(DIRECT + target, content=body(), extensions={"trace": trace})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([str(req.url) for req in attempts], [DIRECT + target, FALLBACK + target])
        self.assertEqual(attempts[1].headers["host"], "storage.example")
        self.assertEqual(attempts[1].extensions["timeout"], timeout.as_dict())
        self.assertIs(attempts[1].extensions["trace"], trace)
        self.assertEqual(traces, ["connection.connect_tcp.failed"])
        self.assertEqual(received, [b"part 1part 2"])
