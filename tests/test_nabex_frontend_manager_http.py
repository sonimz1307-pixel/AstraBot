"""Exercise the actual ASGI Streamable HTTP endpoint without external services."""
import tempfile
import time
import unittest
from pathlib import Path

from starlette.testclient import TestClient
from mcp.server.auth.provider import AccessToken

from nabex_frontend_manager.stage import Stage
from nabex_frontend_manager.tool_boundary import FrontendTools
from nabex_frontend_manager.mcp_adapter import build_server, build_streamable_http_app


class FakeVerifier:
    async def verify_token(self, token):
        if token not in ("reader", "writer"):
            return None
        scopes = ["frontend:read"]
        if token == "writer":
            scopes.append("frontend:write")
        return AccessToken(
            token=token,
            client_id="test-user",
            scopes=scopes,
            expires_at=int(time.time()) + 60,
            resource="https://frontend.example.com/mcp",
        )


class MCPHTTPTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "index.html").write_text("original")
        self.stage = Stage(self.root)
        issuer = "https://auth.example.com"
        resource = "https://frontend.example.com/mcp"
        server = build_server(FrontendTools(self.stage), FakeVerifier(), issuer, resource)
        app = build_streamable_http_app(server, issuer, resource)
        self.client = TestClient(app, base_url="http://localhost:8000")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def request(self, method, params=None, token=None):
        headers = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-03-26",
        }
        if token:
            headers["Authorization"] = "Bearer " + token
        return self.client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        )

    def test_protected_resource_metadata_preserves_exact_issuer(self):
        response = self.client.get("/.well-known/oauth-protected-resource/mcp")
        self.assertEqual(response.status_code, 200)
        metadata = response.json()
        self.assertEqual(metadata["resource"], "https://frontend.example.com/mcp")
        self.assertEqual(metadata["authorization_servers"], ["https://auth.example.com"])
        self.assertEqual(metadata["scopes_supported"], ["frontend:read", "frontend:write"])
        self.assertEqual(metadata["bearer_methods_supported"], ["header"])

    def test_missing_token(self):
        self.assertEqual(self.request("tools/list").status_code, 401)

    def test_invalid_token(self):
        self.assertEqual(self.request("tools/list", token="invalid").status_code, 401)

    def test_initialize(self):
        response = self.request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
            "reader",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["result"]["serverInfo"]["name"],
            "NABEX Frontend Manager",
        )

    def test_list_tools(self):
        response = self.request("tools/list", token="reader")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {tool["name"] for tool in response.json()["result"]["tools"]},
            {
                "list_frontend_files",
                "read_frontend_file",
                "preview_frontend_file",
                "stage_frontend_file",
            },
        )

    def test_reader_cannot_stage(self):
        response = self.request(
            "tools/call",
            {
                "name": "stage_frontend_file",
                "arguments": {
                    "name": "index.html",
                    "content": "modified",
                    "expected_sha256": self.stage.read("index.html")["sha256"],
                },
            },
            "reader",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["result"]["isError"])
        self.assertEqual((self.root / "index.html").read_text(), "original")

    def test_writer_can_stage(self):
        response = self.request(
            "tools/call",
            {
                "name": "stage_frontend_file",
                "arguments": {
                    "name": "index.html",
                    "content": "modified",
                    "expected_sha256": self.stage.read("index.html")["sha256"],
                },
            },
            "writer",
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["result"].get("isError", False))
        self.assertEqual((self.root / "index.html").read_text(), "modified")

    def test_invalid_filename(self):
        response = self.request(
            "tools/call",
            {"name": "read_frontend_file", "arguments": {"name": "../admin.html"}},
            "reader",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["result"]["isError"])

    def test_untrusted_host(self):
        response = self.client.post(
            "/mcp",
            headers={
                "Host": "untrusted.example.com",
                "Authorization": "Bearer reader",
                "Accept": "application/json, text/event-stream",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        self.assertEqual(response.status_code, 421)

    def test_preview_no_write(self):
        old = self.stage.read("index.html")
        response = self.request(
            "tools/call",
            {
                "name": "preview_frontend_file",
                "arguments": {
                    "name": "index.html",
                    "content": "modified",
                    "expected_sha256": old["sha256"],
                },
            },
            "reader",
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["result"].get("isError", False))
        self.assertIn("modified", str(response.json()["result"]))
        self.assertEqual(self.stage.read("index.html"), old)

    def test_preview_stale_hash(self):
        old = self.stage.read("index.html")
        response = self.request(
            "tools/call",
            {
                "name": "preview_frontend_file",
                "arguments": {
                    "name": "index.html",
                    "content": "modified",
                    "expected_sha256": "0" * 64,
                },
            },
            "reader",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["result"]["isError"])
        self.assertEqual(self.stage.read("index.html"), old)
