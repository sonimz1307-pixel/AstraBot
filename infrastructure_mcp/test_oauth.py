import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from .remote_mcp import Verifier, VerifiedAccessToken

class OAuthTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.issuer = "https://issuer.example"
        self.resource = "https://infra.example/mcp"
        self.verifier = Verifier(self.issuer, self.resource,
            self.issuer + "/jwks", {"client-test"}, "admin", {"org-test"})
        p = patch.object(self.verifier.keys, "get_signing_key_from_jwt",
            return_value=SimpleNamespace(key=self.key.public_key()))
        p.start()
        self.addCleanup(p.stop)

    def token(self, **changes):
        claims = dict(iss=self.issuer, aud=self.resource, sub="test-user",
            exp=int(time.time())+300, scope="infrastructure:read",
            client_id="client-test", org_id="org-test", roles=["admin"])
        claims.update(changes)
        return jwt.encode(claims, self.key, algorithm="RS256")

    async def test_valid(self):
        self.assertIsInstance(await self.verifier.verify_token(self.token()), VerifiedAccessToken)

    async def test_invalid_claims(self):
        for changes in [
            {"iss":"https://wrong.example"}, {"aud":"https://wrong.example/mcp"},
            {"exp":1}, {"scope":"analytics:read"}, {"client_id":"wrong"},
            {"org_id":"wrong"}, {"roles":["member"]}, {"sub":""},
            {"sub_profile":"ai_agent"}
        ]:
            with self.subTest(changes=changes):
                self.assertIsNone(await self.verifier.verify_token(self.token(**changes)))

    async def test_invalid_signature(self):
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        claims = jwt.decode(self.token(), options={"verify_signature":False})
        token = jwt.encode(claims, other, algorithm="RS256")
        self.assertIsNone(await self.verifier.verify_token(token))

    async def test_oversized_token(self):
        self.assertIsNone(await self.verifier.verify_token("x"*16385))

    def test_empty_allowlist(self):
        with self.assertRaises(ValueError):
            Verifier(self.issuer,self.resource,self.issuer+"/jwks",set(),"admin",{"org-test"})

if __name__ == "__main__":
    unittest.main()
