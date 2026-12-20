import unittest
from unittest.mock import patch
from starlette.testclient import TestClient
from .remote_mcp import build_server, Verifier

class HTTPTests(unittest.TestCase):
    def setUp(self):
        issuer = "https://issuer.example"
        resource = "https://infra.example/mcp"
        verifier = Verifier(issuer, resource, issuer + "/jwks",
                            {"client-test"}, "admin", {"org-test"})
        self.server = build_server(issuer, resource, verifier)
        self.client = TestClient(self.server.streamable_http_app(),
                                 base_url="https://infra.example")

    def test_health(self):
        with self.client as client:
            response = client.get("/healthz")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"status": "ok"})

    def test_missing_bearer(self):
        with self.client as client:
            response = client.post("/mcp", json={"jsonrpc":"2.0","id":1,
                "method":"tools/list"}, headers={"Accept":"application/json, text/event-stream"})
            self.assertEqual(response.status_code, 401)
            self.assertIn("Bearer", response.headers.get("www-authenticate", ""))

    def test_invalid_bearer(self):
        with patch("infrastructure_mcp.remote_mcp.jwt.PyJWKClient.get_signing_key_from_jwt",
                   side_effect=ValueError("invalid test token")):
            with self.client as client:
                response = client.post("/mcp", json={"jsonrpc":"2.0","id":1,
                    "method":"tools/list"}, headers={"Authorization":"Bearer invalid",
                    "Accept":"application/json, text/event-stream"})
                self.assertEqual(response.status_code, 401)

    def test_resource_metadata(self):
        with self.client as client:
            response = client.get("/.well-known/oauth-protected-resource/mcp")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["resource"], "https://infra.example/mcp")
            self.assertIn("infrastructure:read", response.json()["scopes_supported"])
