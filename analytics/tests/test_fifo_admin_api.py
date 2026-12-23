import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from analytics.fifo_admin_api import router as analytics_router
from app.routers.admin_auth import router as auth_router


FIXTURE = Path(__file__).parent / "fixtures" / "fifo_csv_staging"
URL = "/api/admin/analytics/fifo-snapshot"


class FifoAdminApiTests(unittest.TestCase):
    def test_login_snapshot_refresh_and_logout(self):
        app = FastAPI()
        app.include_router(auth_router)
        app.include_router(analytics_router)
        with TemporaryDirectory() as temp:
            snapshot = Path(temp) / "snapshot"
            shutil.copytree(FIXTURE, snapshot)
            controls = snapshot / "period_platforms.csv"
            valid = (
                "platform,start_at,end_at_exclusive,closing_tokens,control_pass\n"
                "telegram,2026-01-01T00:00:00Z,2029-01-01T00:00:00Z,0,True\n"
                "workspace,2026-01-01T00:00:00Z,2029-01-01T00:00:00Z,3,True\n"
            )
            controls.write_text(valid, encoding="utf-8")
            with patch.dict(os.environ, {
                "ADMIN_TOKEN": "fifo-test-token",
                "ADMIN_SESSION_SECRET": "fifo-test-session-secret",
                "ADMIN_ALLOWED_IPS": "",
                "NABEX_FIFO_SNAPSHOT_DIR": str(snapshot),
                "NABEX_FIFO_SYNTHETIC": "1",
            }), TestClient(app, base_url="https://localhost") as client:
                self.assertEqual(client.get(URL).status_code, 403)
                self.assertEqual(client.get("/admin/analytics.html").status_code, 403)
                self.assertEqual(client.post("/api/admin-auth/login", json={"token": "wrong"}).status_code, 403)
                login = client.post("/api/admin-auth/login", json={"token": "fifo-test-token"})
                self.assertEqual(login.status_code, 200)
                self.assertIn("httponly", login.headers["set-cookie"].lower())
                page = client.get("/admin/analytics.html")
                self.assertEqual(page.status_code, 200)
                self.assertIn("FIFO по платформам", page.text)
                response = client.get(URL)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "private, no-store")
                self.assertEqual(response.json()["rows"], [
                    {"platform": "telegram", "closing_tokens": 0, "revenue_rub": 4.0},
                    {"platform": "workspace", "closing_tokens": 3, "revenue_rub": 11.0},
                ])
                controls.write_text(valid.replace(",3,True", ",4,True"), encoding="utf-8")
                self.assertEqual(client.get(URL).status_code, 503)
                controls.write_text(valid, encoding="utf-8")
                self.assertEqual(client.get(URL).json(), response.json())
                self.assertEqual(client.post("/api/admin-auth/logout").status_code, 200)
                self.assertEqual(client.get(URL).status_code, 403)
