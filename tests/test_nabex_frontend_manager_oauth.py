import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from nabex_frontend_manager.workos_verifier import WorkOSVerifier


class OAuthTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.verifier = WorkOSVerifier(
            "https://auth.example.com",
            "https://frontend.example.com/mcp",
            "org_test",
            "client_test",
            {"user_test"},
        )
        self.verifier.keys = Mock()
        self.verifier.keys.get_signing_key_from_jwt.return_value = SimpleNamespace(
            key=self.key.public_key()
        )

    def token(self, changes=None, key=None, typ="at+jwt"):
        claims = {
            "iss": "https://auth.example.com",
            "aud": "https://frontend.example.com/mcp",
            "sub": "user_test",
            "client_id": "client_test",
            "org_id": "org_test",
            "scope": "frontend:read frontend:write",
            "iat": int(time.time()) - 10,
            "exp": int(time.time()) + 60,
        }
        claims.update(changes or {})
        return jwt.encode(
            claims,
            key or self.key,
            algorithm="RS256",
            headers={"typ": typ, "kid": "test"},
        )

    async def test_rejection_logs_reason_without_token_or_claim_value(self):
        token = self.token({"aud": "https://private.example.com/mcp"})
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            self.assertIsNone(await self.verifier.verify_token(token))
        self.assertEqual(logs.output, ["INFO:uvicorn.error:NABEX frontend OAuth rejected: audience"])

    async def test_valid(self):
        result = await self.verifier.verify_token(self.token())
        self.assertIsNotNone(result)
        self.assertEqual(set(result.scopes), {"frontend:read", "frontend:write"})

    async def test_issuer_matches_exact_workos_metadata_identifier(self):
        self.assertEqual(self.verifier.issuer, "https://auth.example.com")

    async def test_issuer_with_unadvertised_trailing_slash_is_rejected(self):
        self.assertIsNone(
            await self.verifier.verify_token(
                self.token({"iss": "https://auth.example.com/"})
            )
        )

    async def test_invalid_claims(self):
        for changes in (
            {"exp": int(time.time()) - 1},
            {"aud": "https://other.example.com"},
            {"iss": "https://other.example.com"},
            {"org_id": "org_other"},
            {"sub": "user_other"},
            {"client_id": "client_other"},
            {"scope": "openid"},
            {"scope": None},
            {"iat": int(time.time()) + 3600},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(await self.verifier.verify_token(self.token(changes)))

    async def test_missing_client_id(self):
        claims = jwt.decode(self.token(), options={"verify_signature": False})
        claims.pop("client_id")
        token = jwt.encode(
            claims,
            self.key,
            algorithm="RS256",
            headers={"typ": "at+jwt", "kid": "test"},
        )
        self.assertIsNone(await self.verifier.verify_token(token))

    async def test_wrong_signature(self):
        self.assertIsNone(await self.verifier.verify_token(self.token(key=self.other)))

    async def test_wrong_type(self):
        self.assertIsNone(await self.verifier.verify_token(self.token(typ="JWT")))

    async def test_missing_type_header(self):
        token = self.token(typ=None)
        self.assertIsNone(jwt.get_unverified_header(token).get("typ"))
        result = await self.verifier.verify_token(token)
        self.assertIsNotNone(result)

    async def test_read_only(self):
        result = await self.verifier.verify_token(
            self.token({"scope": "frontend:read unknown"})
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.scopes, ["frontend:read"])

    async def test_key_failure(self):
        self.verifier.keys.get_signing_key_from_jwt.side_effect = RuntimeError("unavailable")
        self.assertIsNone(await self.verifier.verify_token(self.token()))

    async def test_malformed(self):
        for token in ("", "broken", "x" * 16385):
            self.assertIsNone(await self.verifier.verify_token(token))
