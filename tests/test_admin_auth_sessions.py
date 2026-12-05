"""Regression tests for NABEX signed administrative sessions."""
import unittest
from unittest.mock import patch

from fastapi import HTTPException, Response
from starlette.requests import Request

from app.services import admin_auth


class AdminAuthSessionTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(
            "os.environ",
            {
                "ADMIN_TOKEN": "test-admin-token",
                "ADMIN_SESSION_SECRET": "test-session-secret",
                "ADMIN_ALLOWED_IPS": "",
                "ADMIN_SESSION_COOKIE_SECURE": "1",
                "ADMIN_SESSION_COOKIE_SAMESITE": "lax",
            },
            clear=False,
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def request(self, cookie=None, ip="127.0.0.1"):
        headers = []
        if cookie:
            headers.append((b"cookie", f"{admin_auth.ADMIN_SESSION_COOKIE_NAME}={cookie}".encode()))
        return Request({
            "type": "http", "http_version": "1.1", "method": "GET",
            "scheme": "https", "path": "/api/admin/analytics",
            "raw_path": b"/api/admin/analytics", "query_string": b"",
            "root_path": "", "headers": headers,
            "client": (ip, 12345), "server": ("testserver", 443),
        })

    def test_valid_and_invalid_admin_token(self):
        self.assertTrue(admin_auth.verify_admin_token("test-admin-token"))
        self.assertFalse(admin_auth.verify_admin_token("wrong-token"))

    def test_signed_session_is_valid(self):
        token = admin_auth.create_admin_session_token()
        claims = admin_auth.decode_admin_session_token(token)
        self.assertEqual(claims["aud"], "nabex-admin")
        self.assertEqual(claims["scope"], "admin")
        self.assertTrue(admin_auth.has_valid_admin_session(self.request(token)))

    def test_tampered_session_is_rejected(self):
        token = admin_auth.create_admin_session_token()
        header, payload, signature = token.split(".")
        changed_signature = ("A" if signature[0] != "A" else "B") + signature[1:]
        tampered = f"{header}.{payload}.{changed_signature}"
        self.assertFalse(admin_auth.has_valid_admin_session(self.request(tampered)))

    def test_expired_session_is_rejected(self):
        with patch.object(admin_auth.time, "time", return_value=1_000_000):
            token = admin_auth.create_admin_session_token(ttl_seconds=300)
        with patch.object(admin_auth.time, "time", return_value=1_000_301):
            self.assertFalse(admin_auth.has_valid_admin_session(self.request(token)))

    def test_rotated_admin_token_invalidates_old_session(self):
        token = admin_auth.create_admin_session_token()
        with patch.dict("os.environ", {"ADMIN_TOKEN": "rotated-token"}):
            self.assertFalse(admin_auth.has_valid_admin_session(self.request(token)))

    def test_cookie_is_http_only_secure_and_samesite(self):
        response = Response()
        admin_auth.set_admin_session_cookie(response)
        cookie = response.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("secure", cookie)
        self.assertIn("samesite=lax", cookie)

    def test_logout_clears_cookie(self):
        response = Response()
        admin_auth.clear_admin_session_cookie(response)
        cookie = response.headers["set-cookie"].lower()
        self.assertIn("max-age=0", cookie)
        self.assertIn("httponly", cookie)

    def test_unauthenticated_request_is_rejected(self):
        with self.assertRaises(HTTPException) as error:
            admin_auth.require_admin_request(self.request())
        self.assertEqual(error.exception.status_code, 403)

    def test_valid_session_allows_request(self):
        token = admin_auth.create_admin_session_token()
        admin_auth.require_admin_request(self.request(token))

    def test_legacy_header_token_fallback_is_preserved(self):
        admin_auth.require_admin_request(self.request(), x_admin_token="test-admin-token")

    def test_disallowed_ip_is_rejected(self):
        with patch.dict("os.environ", {"ADMIN_ALLOWED_IPS": "192.0.2.10"}):
            with self.assertRaises(HTTPException) as error:
                admin_auth.require_admin_request(self.request())
        self.assertEqual(error.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
