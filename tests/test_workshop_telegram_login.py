"""Offline HTTP and mobile Edge check for Telegram Workshop login."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlencode, urlsplit

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from httpx import ReadError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.routers import web_workspace_api as workspace
from app.services import workspace_account_service as accounts
from app.services import workspace_auth as auth

TOKEN = "123456:local-test-bot-token"
TELEGRAM_ID = 31001
ACCOUNT_ID = 42001
AUTH_PATH = "/api/workspace/auth/telegram/webapp"
LEGAL_PATH = "/api/workspace/legal/accept-current"
PROFILE = {"workspace_user_id": ACCOUNT_ID, "linked_telegram_user_id": TELEGRAM_ID, "username": "workshop_test"}
DRAFT = {"id": "11111111-1111-4111-8111-111111111111", "title": "Черновик того же аккаунта", "type": "photo", "status": "draft"}
SITE = ROOT / "production/timeweb/site"
STATIC = {
    "/trends": ("trends.html", "text/html; charset=utf-8"),
    "/trends.css": ("trends.css", "text/css; charset=utf-8"),
}
STATIC.update({
    "/" + name: (name, "text/javascript; charset=utf-8")
    for name in ("trends.js", "trends-media.js", "trends-catalog-video.js")
})
app = FastAPI()
app.post(AUTH_PATH)(workspace.workspace_auth_telegram_webapp)
app.post("/api/workspace/logout")(workspace.workspace_logout)
app.post(LEGAL_PATH)(workspace.workspace_legal_accept_current)
app.get("/api/workspace/me")(workspace.workspace_me)


@app.get("/api/creator/trends")
async def own_trends(user: dict = Depends(auth.get_current_workspace_user)):
    assert user["workspace_user_id"] == ACCOUNT_ID
    assert user["linked_telegram_user_id"] == TELEGRAM_ID
    return {"items": [DRAFT]}


def signed_launch(auth_date=None):
    fields = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "user": json.dumps({"id": TELEGRAM_ID, "first_name": "Тест"}, ensure_ascii=False),
        "query_id": "fixture",
    }
    key = hmac.digest(b"WebAppData", TOKEN.encode(), "sha256")
    message = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    fields["hash"] = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class LocalWorkshop(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path in STATIC:
            filename, kind = STATIC[path]
            self.reply(200, (SITE / filename).read_bytes(), kind)
        elif path == "/api/trends/config":
            self.reply(200, b'{"marketplace_enabled":true,"creation_enabled":true}', "application/json")
        elif path == "/api/trends":
            self.reply(200, b'{"items":[]}', "application/json")
        elif path in {"/api/workspace/me", "/api/creator/trends"}:
            self.forward("GET", path)
        else:
            self.reply(404, b"", "text/plain")

    def do_POST(self):
        if self.path not in {AUTH_PATH, "/api/workspace/logout", LEGAL_PATH}:
            self.reply(405, b"", "text/plain")
            return
        self.forward("POST", self.path, self.rfile.read(int(self.headers.get("Content-Length", 0))))

    def forward(self, method, path, body=None):
        # A fresh transport per request keeps cookie ownership in the browser.
        client = TestClient(app)
        response = client.request(method, path, content=body, headers={
            key: self.headers[key] for key in ("Origin", "Cookie", "Content-Type", "Authorization") if key in self.headers
        })
        cookie = None if self.headers.get("X-Workshop-Test-Drop-Cookie") == "1" else response.headers.get("set-cookie")
        self.reply(response.status_code, response.content, "application/json", cookie)

    def reply(self, status, body, content_type, cookie=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def main():
    with ThreadingHTTPServer(("127.0.0.1", 0), LocalWorkshop) as server, ExitStack() as mocks:
        origin = f"http://127.0.0.1:{server.server_port}"
        mocks.enter_context(patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": TOKEN, "WORKSPACE_ALLOWED_ORIGINS": origin}))
        mocks.enter_context(patch.object(auth, "WORKSPACE_AUTH_SECRET", "workshop-local-test-secret-only"))
        mocks.enter_context(patch.object(workspace, "WORKSPACE_SESSION_COOKIE_SECURE", False))
        mocks.enter_context(patch.object(workspace, "WORKSPACE_SESSION_COOKIE_DOMAIN", None))
        find_user = mocks.enter_context(patch.object(workspace, "_find_existing_bot_user", return_value={"telegram_user_id": TELEGRAM_ID}))
        account = {"id": ACCOUNT_ID, "telegram_user_id": TELEGRAM_ID}
        updates = []
        lost_responses = 1
        remaining_losses = 0

        def update_existing(payload):
            def update_by_id(field, account_id):
                assert (field, account_id) == ("id", ACCOUNT_ID)

                def execute():
                    nonlocal remaining_losses
                    updates.append((account_id, payload.copy()))
                    # PostgREST applies the first update before its response is lost.
                    account.update(payload)
                    if remaining_losses:
                        remaining_losses -= 1
                        raise ReadError("Lost workspace_accounts update response")
                    return SimpleNamespace(data=[account.copy()])

                return SimpleNamespace(execute=execute)

            return SimpleNamespace(eq=update_by_id)

        def resolve_account(verified, existing):
            nonlocal remaining_losses
            remaining_losses = lost_responses
            return accounts.get_or_create_workspace_account_for_telegram(verified, existing)

        table = Mock()
        lookup = table.select.return_value.eq.return_value.limit.return_value
        lookup.execute.side_effect = lambda: SimpleNamespace(data=[account.copy()])
        table.update.side_effect = update_existing
        table.insert.side_effect = AssertionError("Retry attempted to create a duplicate account")
        table.upsert.side_effect = AssertionError("Retry attempted to upsert an existing account")
        supabase = Mock()
        supabase.table.return_value = table
        mocks.enter_context(patch.object(accounts, "supabase", supabase))
        activity = mocks.enter_context(patch.object(accounts, "track_user_activity"))
        balance_sync = mocks.enter_context(patch.object(accounts, "_sync_linked_telegram_balance"))
        ensure_user = mocks.enter_context(patch.object(accounts, "ensure_user_row"))
        resolve = mocks.enter_context(patch.object(workspace, "get_or_create_workspace_account_for_telegram", side_effect=resolve_account))
        mocks.enter_context(patch.object(workspace, "ensure_workspace_account_from_claims", return_value=account))
        mocks.enter_context(patch.object(workspace, "account_to_workspace_user_payload", return_value=PROFILE))
        legal = mocks.enter_context(patch.object(workspace, "current_legal_acceptance_status", return_value={"complete": True}))
        mocks.enter_context(patch.object(auth, "current_legal_acceptance_status", side_effect=lambda **kwargs: legal(**kwargs)))
        mocks.enter_context(patch.object(workspace, "get_balance", return_value=0))
        mocks.enter_context(patch.object(workspace, "_workspace_subscription_payload", return_value={}))
        mocks.enter_context(patch.object(workspace, "_workspace_kling45_capabilities", return_value={}))
        launch = signed_launch()
        headers = {"Origin": origin}
        client = TestClient(app)
        for invalid in (launch.replace(str(TELEGRAM_ID), "31002"), signed_launch(int(time.time()) - 90000), launch + "&auth_date=0"):
            response = client.post(AUTH_PATH, json={"init_data": invalid}, headers=headers)
            assert response.status_code == 401 and "set-cookie" not in response.headers
        response = client.post(AUTH_PATH, json={"init_data": launch}, headers={"Origin": "https://example.invalid"})
        assert response.status_code == 403 and "set-cookie" not in response.headers
        find_user.assert_not_called()

        other_session = auth.create_access_token(user={
            "workspace_user_id": 42002, "linked_telegram_user_id": 31002,
        })
        client.cookies.set(auth.WORKSPACE_SESSION_COOKIE_NAME, other_session)
        conflict = client.post(AUTH_PATH, json={"init_data": launch}, headers=headers)
        assert conflict.status_code == 409 and "set-cookie" not in conflict.headers
        resolve.assert_not_called()

        lost_responses = 2
        unavailable = TestClient(app, raise_server_exceptions=False)
        failed = unavailable.post(AUTH_PATH, json={"init_data": launch}, headers=headers)
        assert failed.status_code == 503 and "set-cookie" not in failed.headers, failed.text
        assert failed.headers.get("Retry-After") == "1"
        assert "access_token" not in failed.json()
        assert unavailable.get("/api/creator/trends").status_code == 401
        assert len(updates) == 2 and updates[0] == updates[1]
        activity.assert_not_called()
        lost_responses = 1

        legal.return_value = {"complete": False}
        guest = TestClient(app)
        pending = guest.post(AUTH_PATH, json={"init_data": launch}, headers=headers)
        assert pending.status_code == 200 and "httponly" in pending.headers["set-cookie"].lower()
        assert guest.get("/api/creator/trends").status_code == 428
        # A valid exchange alone does not authenticate the next cookie-free request.
        cookie_free = TestClient(app)
        assert cookie_free.get("/api/workspace/me").status_code == 401
        pending_bearer = {"Authorization": "Bearer " + pending.json()["access_token"]}
        assert cookie_free.get("/api/workspace/me", headers=pending_bearer).status_code == 200
        assert cookie_free.get("/api/creator/trends", headers=pending_bearer).status_code == 428
        legal.return_value = {"complete": True}

        author = TestClient(app)
        signed_in = author.post(AUTH_PATH, json={"init_data": launch}, headers=headers)
        assert signed_in.status_code == 200
        assert author.get("/api/creator/trends").json() == {"items": [DRAFT]}
        assert len(updates) == 6 and updates[::2] == updates[1::2]
        table.insert.assert_not_called()
        table.upsert.assert_not_called()
        assert activity.call_count == balance_sync.call_count == ensure_user.call_count == 2
        print("Telegram profile: the update retry keeps the account ID, performs no inserts, and opens My Trends.", flush=True)
        print("Telegram server: unsigned changes, expired data, repeated fields and foreign origin rejected; other sessions and consent gates preserved.", flush=True)

        def record_consent(*, account_id, terms_accepted, personal_data_accepted, **_):
            assert account_id == ACCOUNT_ID
            assert terms_accepted is True and personal_data_accepted is True
            legal.return_value = {"complete": True}
            return legal.return_value

        legal.return_value = {"complete": False}
        accept = mocks.enter_context(patch.object(workspace, "ensure_current_legal_acceptance", side_effect=record_consent))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            subprocess.run(
                ["node", str(ROOT / "tests/test_workshop_telegram_login_mobile.mjs"), origin],
                input=json.dumps({"initData": launch, "otherSession": other_session,
                                  "cookieName": auth.WORKSPACE_SESSION_COOKIE_NAME}),
                encoding="utf-8", check=True, timeout=180,
            )
            assert accept.call_count == 1
            assert resolve.call_count == 10  # Three HTTP logins, account switch and six mobile scenarios.
            assert all(call.args[0]["id"] == TELEGRAM_ID for call in resolve.call_args_list)
            assert all(call.args == (TELEGRAM_ID,) for call in find_user.call_args_list)
            assert len(updates) == 2 * resolve.call_count
            assert updates[::2] == updates[1::2]
            table.insert.assert_not_called()
            table.upsert.assert_not_called()
            assert activity.call_count == balance_sync.call_count == ensure_user.call_count == resolve.call_count - 1
            print("Telegram profile: a lost update response repeats the same PATCH, with no account creation or duplicate side effects.", flush=True)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
