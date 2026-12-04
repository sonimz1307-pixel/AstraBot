import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient
from analytics.remote_mcp import Verifier, build_server

ISSUER = "https://auth.example.test"
RESOURCE = "https://analytics.example.test/mcp"

class RemoteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.verifier = Verifier(ISSUER, RESOURCE, ISSUER + "/jwks")
        self.verifier.keys = Mock()
        self.verifier.keys.get_signing_key_from_jwt.return_value = SimpleNamespace(key=self.key.public_key())

    def token(self, **changes):
        claims = dict(iss=ISSUER, aud=RESOURCE, sub="test-user",
                      exp=int(time.time())+300, scope="analytics:read")
        claims.update(changes)
        return jwt.encode(claims, self.key, algorithm="RS256")

    def test_valid(self):
        self.assertIsNotNone(self.verifier.decode(self.token()))

    def test_expired(self):
        with self.assertRaises(jwt.ExpiredSignatureError):
            self.verifier.decode(self.token(exp=1))

    def test_audience(self):
        with self.assertRaises(jwt.InvalidAudienceError):
            self.verifier.decode(self.token(aud="other"))

    def test_issuer(self):
        with self.assertRaises(jwt.InvalidIssuerError):
            self.verifier.decode(self.token(iss="https://other.test"))

    def test_scope(self):
        self.assertIsNone(self.verifier.decode(self.token(scope="other")))

    def test_protocol(self):
        reader = Mock(return_value=[{"unique_clients":3}])
        server = build_server(ISSUER, RESOURCE, self.verifier, reader=reader)
        headers = {"Accept":"application/json, text/event-stream",
                   "Authorization":"Bearer "+self.token(),
                   "MCP-Protocol-Version":"2025-03-26"}
        with TestClient(server.streamable_http_app(), base_url="https://analytics.example.test") as client:
            def rpc(method, params=None, auth=True):
                body = {"jsonrpc":"2.0","id":1,"method":method,"params":params or {}}
                return client.post("/mcp",json=body,headers=headers if auth else {"Accept":headers["Accept"]})
            self.assertEqual(rpc("tools/list",auth=False).status_code,401)
            reader.assert_not_called()
            init = rpc("initialize",{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"test","version":"1"}})
            self.assertEqual(init.status_code,200)
            self.assertIn("result",init.json())
            listed = rpc("tools/list").json()["result"]["tools"]
            self.assertEqual({t["name"] for t in listed},{"get_clients","get_metrics"})
            called = rpc("tools/call",{"name":"get_clients","arguments":{}})
            self.assertEqual(called.status_code,200)
            self.assertFalse(called.json()["result"].get("isError",False))
            reader.assert_called_once_with("clients")
