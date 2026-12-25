"""Exercise the release routes without connecting to any service."""
import os
import secrets
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["WORKSPACE_AUTH_SECRET"] = secrets.token_urlsafe(36)
A, B, OUTSIDER = 990000100003, 990000100004, 994800106013
TREND = "a0517e62-5850-4b0d-aade-163ae790fe01"

database = ModuleType("db_supabase")
database.supabase = None
billing = ModuleType("billing_db")
billing.resolve_billing_user_id = int
billing.supabase = None
sys.modules["db_supabase"] = database
sys.modules["billing_db"] = billing

from app.routers import trend_marketplace_api as routes
from app.services import workspace_auth

routes.ROOT = ROOT / "production/timeweb/site"
app = FastAPI()
app.include_router(routes.router)
app.include_router(routes.page_router)
flags = {"marketplace_enabled": True, "creation_enabled": True, "rewards_enabled": False, "payouts_enabled": False}
post_headers = {"Origin": "http://testserver"}
run_paths = (f"/api/trends/{TREND}/run", f"/api/creator/trends/{TREND}/test-generate")


def session(client, account):
    client.cookies.clear()
    if account:
        token = workspace_auth.create_access_token(user={"workspace_user_id": account, "telegram_user_id": account})
        client.cookies.set(workspace_auth.WORKSPACE_SESSION_COOKIE_NAME, token)


def main():
    with patch.dict(os.environ, {"TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS": f"{A},{B}"}), \
         patch.object(routes.svc, "one", return_value={"config": flags}), \
         patch.object(routes.svc, "list_public", return_value={"items": []}), \
         patch.object(workspace_auth, "current_legal_acceptance_status", return_value={"complete": True}), \
         patch.object(routes.svc, "start_generation", return_value={"id": "fixture"}) as dispatch:
        with TestClient(app) as client:
            os.environ.pop("TREND_GENERATION_ENABLED", None)
            for account in (A, B):
                session(client, account)
                assert client.get("/trends").status_code == 200
                assert client.get("/api/trends").status_code == 200
                for path in run_paths:
                    assert client.post(path, json={}, headers=post_headers).status_code == 503
            for account in (None, OUTSIDER):
                session(client, account)
                assert client.get("/trends").status_code == 403
                assert client.get("/api/trends").status_code == 403
                for path in run_paths:
                    assert client.post(path, json={}, headers=post_headers).status_code == 403
            assert not dispatch.called
            session(client, A)
            for value in ("0", "invalid"):
                os.environ["TREND_GENERATION_ENABLED"] = value
                for path in run_paths:
                    assert client.post(path, json={}, headers=post_headers).status_code == 503
            assert not dispatch.called
            os.environ["TREND_GENERATION_ENABLED"] = "1"
            for path in run_paths:
                assert client.post(path, json={}, headers=post_headers).status_code == 200
            assert dispatch.call_count == 2
            os.environ.pop("TREND_GENERATION_ENABLED")
            os.environ.pop("TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS")
            assert client.post(run_paths[0], json={}, headers=post_headers).status_code == 200
            assert dispatch.call_count == 3
    print("A/B admission, outsider refusal, closed-mode default, explicit pause and legacy default verified")


if __name__ == "__main__":
    main()
