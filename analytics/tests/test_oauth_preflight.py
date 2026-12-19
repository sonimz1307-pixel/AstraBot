import json
import unittest
from unittest.mock import MagicMock, Mock, call, patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from analytics.oauth_preflight import MAX_DOCUMENT_BYTES, _fetch_json, check_metadata


ISSUER = "https://auth.example.test"
RESOURCE = "https://analytics.example.test/mcp"
JWKS = ISSUER + "/oauth2/jwks"
RESOURCE_METADATA = "https://analytics.example.test/.well-known/oauth-protected-resource/mcp"
ISSUER_METADATA = ISSUER + "/.well-known/oauth-authorization-server"


class OAuthPreflightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        public_key = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()
        cls.rsa_key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(public_key))

    def setUp(self):
        self.documents = {
            RESOURCE_METADATA: {
                "resource": RESOURCE,
                "authorization_servers": [ISSUER],
                "scopes_supported": ["analytics:read"],
                "bearer_methods_supported": ["header"],
            },
            ISSUER_METADATA: {
                "issuer": ISSUER,
                "authorization_endpoint": ISSUER + "/oauth2/authorize",
                "token_endpoint": ISSUER + "/oauth2/token",
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
                "scopes_supported": ["openid", "profile"],
            },
            JWKS: {"keys": [self.rsa_key]},
        }
        self.fetch = Mock(side_effect=self.documents.__getitem__)

    def check(self):
        return check_metadata(ISSUER, RESOURCE, JWKS, fetch=self.fetch)

    def test_accepts_workos_metadata_with_configured_jwks_and_no_public_custom_scope(self):
        self.check()
        self.assertEqual(self.fetch.call_args_list, [
            call(RESOURCE_METADATA), call(ISSUER_METADATA), call(JWKS),
        ])

    def test_rejects_mismatched_resource(self):
        self.documents[RESOURCE_METADATA]["resource"] = RESOURCE + "/"
        with self.assertRaisesRegex(ValueError, "NABEX_OAUTH_RESOURCE"):
            self.check()
        self.fetch.assert_called_once_with(RESOURCE_METADATA)

    def test_requires_exact_issuer_in_both_metadata_documents(self):
        for url, field, value in (
            (RESOURCE_METADATA, "authorization_servers", [ISSUER + "/"]),
            (ISSUER_METADATA, "issuer", ISSUER + "/"),
        ):
            with self.subTest(field=field):
                original = self.documents[url][field]
                self.documents[url][field] = value
                try:
                    with self.assertRaisesRegex(ValueError, "issuer|NABEX_OAUTH_ISSUER"):
                        self.check()
                finally:
                    self.documents[url][field] = original

    def test_rejects_missing_pkce_and_registered_client_authentication(self):
        self.documents[ISSUER_METADATA]["code_challenge_methods_supported"] = ["plain"]
        with self.assertRaisesRegex(ValueError, "PKCE S256"):
            self.check()
        self.documents[ISSUER_METADATA]["code_challenge_methods_supported"] = ["S256"]
        self.documents[ISSUER_METADATA]["token_endpoint_auth_methods_supported"] = ["none"]
        with self.assertRaisesRegex(ValueError, "client_secret_post"):
            self.check()

    def test_rejects_advertised_jwks_mismatch_before_loading_keys(self):
        self.documents[ISSUER_METADATA]["jwks_uri"] = ISSUER + "/other-jwks"
        with self.assertRaisesRegex(ValueError, "NABEX_OAUTH_JWKS"):
            self.check()
        self.assertNotIn(call(JWKS), self.fetch.call_args_list)

    def test_rejects_jwks_without_a_usable_signing_key(self):
        self.documents[JWKS] = {"keys": [{**self.rsa_key, "alg": "RS512"}]}
        with self.assertRaisesRegex(ValueError, "RS256 signing key"):
            self.check()

    def test_http_failure_diagnostic_names_the_document_without_request_details(self):
        self.fetch.side_effect = OSError("sensitive connection details")
        with self.assertRaisesRegex(ValueError, "^Protected resource metadata did not return valid JSON over HTTPS$"):
            self.check()

    def test_fetch_uses_an_unauthenticated_get_and_bounds_the_body(self):
        with patch("analytics.oauth_preflight.build_opener") as build:
            response = MagicMock()
            response.__enter__.return_value.read.return_value = b" " * (MAX_DOCUMENT_BYTES + 1)
            build.return_value.open.return_value = response
            with self.assertRaisesRegex(ValueError, "too large"):
                _fetch_json(JWKS)
        request = build.return_value.open.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.header_items(), [("Accept", "application/json")])
        self.assertEqual(build.return_value.open.call_args.kwargs, {"timeout": 5})
        response.__enter__.return_value.read.assert_called_once_with(MAX_DOCUMENT_BYTES + 1)
