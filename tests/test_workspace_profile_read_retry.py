"""Verify retries for Telegram login and profile reads with an isolated Supabase fixture."""

import hashlib
import hmac
import json
import os
import time
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from urllib.parse import urlencode

from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ReadError

import billing_db
from app.routers import trend_marketplace_api as workshop
from app.routers import web_workspace_api as workspace
from app.services import workspace_account_service as accounts
from app.services import workspace_auth as auth


ORIGIN = "https://workshop.example.test"
BOT_TOKEN = "123456:workspace-profile-test"
ACCOUNT_ID = 42001
TELEGRAM_ID = 31001
ACCOUNT = {"id": ACCOUNT_ID, "telegram_user_id": TELEGRAM_ID}
PROFILE = {"workspace_user_id": ACCOUNT_ID, "linked_telegram_user_id": TELEGRAM_ID}
DRAFT = {"id": "fixture-draft", "title": "Workspace draft"}


def signed_launch():
    fields = {"auth_date": str(int(time.time())), "user": json.dumps({"id": TELEGRAM_ID})}
    secret = hmac.digest(b"WebAppData", BOT_TOKEN.encode(), "sha256")
    message = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    fields["hash"] = hmac.new(secret, message.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class WorkspaceProfileReadRetryTests(unittest.TestCase):
    def setUp(self):
        mocks = self.enterContext(ExitStack())
        db = Mock()
        self.table = db.table.return_value
        self.query = self.table.select.return_value
        self.query.eq.return_value = self.query
        self.query.limit.return_value = self.query
        self.query.execute.return_value = SimpleNamespace(data=[ACCOUNT])
        mocks.enter_context(patch.object(accounts, "supabase", db))
        mocks.enter_context(patch.object(accounts, "sleep"))
        self.sync_balance = mocks.enter_context(patch.object(accounts, "_sync_linked_telegram_balance"))
        self.ensure_balance = mocks.enter_context(patch.object(accounts, "ensure_user_row"))
        mocks.enter_context(patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": BOT_TOKEN, "WORKSPACE_ALLOWED_ORIGINS": ORIGIN,
        }))
        mocks.enter_context(patch.object(auth, "WORKSPACE_AUTH_SECRET", "workspace-profile-fixture-secret"))
        mocks.enter_context(patch.object(workspace, "WORKSPACE_SESSION_COOKIE_DOMAIN", None))
        mocks.enter_context(patch.object(workspace, "_find_existing_bot_user", return_value=ACCOUNT))
        self.resolve_telegram_account = mocks.enter_context(
            patch.object(workspace, "get_or_create_workspace_account_for_telegram", return_value=ACCOUNT)
        )
        self.track_activity = mocks.enter_context(patch.object(accounts, "track_user_activity"))
        self.user_payload = mocks.enter_context(
            patch.object(workspace, "account_to_workspace_user_payload", return_value=PROFILE)
        )
        self.workspace_balance = mocks.enter_context(patch.object(workspace, "get_balance", return_value=0))
        mocks.enter_context(patch.object(workspace, "_workspace_subscription_payload", return_value={}))
        mocks.enter_context(patch.object(workspace, "_workspace_kling45_capabilities", return_value={}))
        for module in (auth, workspace):
            mocks.enter_context(patch.object(module, "current_legal_acceptance_status", return_value={"complete": True}))
        mocks.enter_context(patch.object(workshop.svc, "resolve_billing_user_id", side_effect=int))
        self.creator_cards = mocks.enter_context(patch.object(workshop.svc, "rpc", return_value=[DRAFT]))
        mocks.enter_context(patch.object(workshop.svc, "projection_cache", return_value={}))
        mocks.enter_context(patch.object(workshop.svc, "creator_detail", return_value=DRAFT))
        mocks.enter_context(patch.object(workshop.svc, "creator_stats", return_value={}))

        app = FastAPI()
        app.post("/api/workspace/auth/telegram/webapp")(workspace.workspace_auth_telegram_webapp)
        app.get("/api/workspace/me")(workspace.workspace_me)
        app.get("/api/creator/trends")(workshop.creator_trends)
        self.client = mocks.enter_context(TestClient(app, base_url=ORIGIN, raise_server_exceptions=False))

    def telegram_login(self):
        return self.client.post(
            "/api/workspace/auth/telegram/webapp",
            json={"init_data": signed_launch()},
            headers={"Origin": ORIGIN},
        )

    def login(self):
        response = self.telegram_login()
        self.assertEqual(response.status_code, 200, response.text)
        self.client.cookies.clear()
        return {"Authorization": "Bearer " + response.json()["access_token"]}

    def lose_telegram_update_responses(self, count):
        self.resolve_telegram_account.side_effect = accounts.get_or_create_workspace_account_for_telegram
        stored_account = ACCOUNT.copy()
        attempts = []
        update = self.table.update.return_value
        update.eq.return_value = update

        def execute_update():
            payload = self.table.update.call_args.args[0]
            account_id = update.eq.call_args.args[1]
            attempts.append((account_id, payload.copy()))
            stored_account.update(payload)
            if len(attempts) <= count:
                raise ReadError("lost response after the update was applied")
            return SimpleNamespace(data=[stored_account.copy()])

        update.execute.side_effect = execute_update
        return attempts

    def test_telegram_login_recovers_after_lost_update_response(self):
        attempts = self.lose_telegram_update_responses(1)

        headers = self.login()

        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(attempts[0][0], ACCOUNT_ID)
        self.table.insert.assert_not_called()
        self.table.upsert.assert_not_called()
        self.track_activity.assert_called_once()
        self.sync_balance.assert_called_once()
        self.ensure_balance.assert_called_once_with(ACCOUNT_ID)

        profile = self.client.get("/api/workspace/me", headers=headers)
        self.assertEqual(profile.status_code, 200, profile.text)
        self.assertEqual(profile.json()["user"]["workspace_user_id"], ACCOUNT_ID)
        trends = self.client.get("/api/creator/trends", headers=headers)
        self.assertEqual(trends.status_code, 200, trends.text)
        self.assertEqual(trends.json()["items"], [DRAFT])
        self.creator_cards.assert_called_once_with("creator_cards", user_id=ACCOUNT_ID)

    def test_telegram_login_returns_503_if_both_update_responses_are_lost(self):
        attempts = self.lose_telegram_update_responses(2)

        response = self.telegram_login()

        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.headers["Retry-After"], "1")
        self.assertNotIn("set-cookie", response.headers)
        self.assertNotIn("access_token", response.json())
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.table.insert.assert_not_called()
        self.table.upsert.assert_not_called()
        self.track_activity.assert_not_called()
        self.sync_balance.assert_not_called()
        self.ensure_balance.assert_not_called()

    def test_profile_recovers_after_two_transport_errors(self):
        headers = self.login()
        self.query.execute.side_effect = [ReadError("lost response"), ReadError("lost response"), SimpleNamespace(data=[ACCOUNT])]

        response = self.client.get("/api/workspace/me", headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["user"]["workspace_user_id"], ACCOUNT_ID)
        self.assertEqual(self.query.execute.call_count, 3)
        self.query.eq.assert_called_once_with("id", ACCOUNT_ID)
        self.table.upsert.assert_not_called()
        self.sync_balance.assert_called_once_with(ACCOUNT)
        self.ensure_balance.assert_called_once_with(ACCOUNT_ID)

        trends = self.client.get("/api/creator/trends", headers=headers)
        self.assertEqual(trends.status_code, 200, trends.text)
        self.assertEqual(trends.json()["items"], [DRAFT])
        self.creator_cards.assert_called_once_with("creator_cards", user_id=ACCOUNT_ID)

    def simulate_balance_reads(self, responses):
        db = Mock()
        table = db.table.return_value
        query = table.select.return_value.eq.return_value.limit.return_value
        query.execute.side_effect = responses
        self.enterContext(patch.object(billing_db, "supabase", db))
        self.enterContext(patch.object(billing_db, "resolve_billing_user_id", side_effect=int))
        self.enterContext(patch.object(billing_db, "_ensure_user_row_raw"))
        self.enterContext(patch.object(billing_db, "sleep"))
        self.user_payload.side_effect = accounts.account_to_workspace_user_payload
        self.workspace_balance.side_effect = billing_db.get_balance
        return db, table, query

    def test_telegram_login_recovers_after_two_balance_read_errors(self):
        balance = SimpleNamespace(data=[{"balance_tokens": 37}])
        db, table, query = self.simulate_balance_reads([
            ReadError("lost balance response"), ReadError("lost balance response"), balance, balance,
            balance, balance,
        ])

        response = self.telegram_login()

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(query.execute.call_count, 4)
        self.assertEqual(db.table.call_args_list, [call("bot_user_balance")] * 2)
        table.insert.assert_not_called()
        db.rpc.assert_not_called()
        self.resolve_telegram_account.assert_called_once()

        self.client.cookies.clear()
        headers = {"Authorization": "Bearer " + response.json()["access_token"]}
        profile = self.client.get("/api/workspace/me", headers=headers)
        self.assertEqual(profile.status_code, 200, profile.text)
        self.assertEqual(profile.json()["user"]["workspace_user_id"], ACCOUNT_ID)
        self.assertEqual(profile.json()["balance_tokens"], 37)
        self.assertEqual(profile.json()["user"]["balance_tokens"], 37)
        trends = self.client.get("/api/creator/trends", headers=headers)
        self.assertEqual(trends.status_code, 200, trends.text)
        self.assertEqual(trends.json()["items"], [DRAFT])
        self.creator_cards.assert_called_once_with("creator_cards", user_id=ACCOUNT_ID)

    def test_telegram_login_reports_exhausted_balance_reads_without_cookie(self):
        db, table, query = self.simulate_balance_reads(ReadError("simulated transport outage"))

        response = self.telegram_login()

        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.headers["Retry-After"], "1")
        self.assertNotIn("access_token", response.json())
        self.assertNotIn("set-cookie", response.headers)
        self.assertEqual(query.execute.call_count, 3)
        table.insert.assert_not_called()
        db.rpc.assert_not_called()
        self.resolve_telegram_account.assert_called_once()

    def test_persistent_error_still_returns_503_without_writing(self):
        headers = self.login()
        self.query.execute.side_effect = ReadError("simulated transport outage")

        response = self.client.get("/api/workspace/me", headers=headers)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("access_token", response.json())
        self.assertNotIn("set-cookie", response.headers)
        self.assertEqual(self.query.execute.call_count, 3)
        self.table.upsert.assert_not_called()
        self.sync_balance.assert_not_called()
        self.ensure_balance.assert_not_called()

    def test_unauthenticated_request_does_not_read_supabase(self):
        response = self.client.get("/api/workspace/me")
        self.assertEqual(response.status_code, 401)
        self.query.execute.assert_not_called()
