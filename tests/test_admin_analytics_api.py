"""Security tests for the read-only NABEX admin analytics HTTP API."""
import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from analytics.admin_api import router


class AdminAnalyticsApiTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(
            os.environ,
            {
                "ADMIN_TOKEN": "analytics-test-token",
                "ADMIN_SESSION_SECRET": "analytics-test-session-secret",
                "ADMIN_ALLOWED_IPS": "",
            },
            clear=False,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        app = FastAPI()
        app.include_router(router)
        self.client = TestClient(app)

    @patch("analytics.admin_api.query", return_value=[{"unique_clients": 12}])
    def test_requires_admin_authentication(self, query_mock):
        response = self.client.get(
            "/api/admin/analytics/metrics", params={"metric": "clients"}
        )
        self.assertEqual(response.status_code, 403)
        query_mock.assert_not_called()

    @patch("analytics.admin_api.query", return_value=[{"unique_clients": 12}])
    def test_authorized_clients_snapshot_is_read_only(self, query_mock):
        response = self.client.get(
            "/api/admin/analytics/metrics",
            params={"metric": "clients"},
            headers={"X-Admin-Token": "analytics-test-token"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"], [{"unique_clients": 12}])
        query_mock.assert_called_once_with("clients")

    @patch("analytics.admin_api.query")
    def test_invalid_metric_is_rejected(self, query_mock):
        response = self.client.get(
            "/api/admin/analytics/metrics",
            params={"metric": "drop_tables", "start": "2026-01-01", "end": "2026-01-02"},
            headers={"X-Admin-Token": "analytics-test-token"},
        )
        self.assertEqual(response.status_code, 400)
        query_mock.assert_not_called()

    @patch("analytics.admin_api.query", return_value=[{"total": 1}])
    def test_authorized_date_range_metric(self, query_mock):
        response = self.client.get(
            "/api/admin/analytics/metrics",
            params={"metric": "payments", "start": "2026-01-01", "end": "2026-01-02"},
            headers={"X-Admin-Token": "analytics-test-token"},
        )
        self.assertEqual(response.status_code, 200)
        query_mock.assert_called_once_with("payments", "2026-01-01", "2026-01-02")

    @patch("analytics.admin_api.query", return_value=[{"recorded_rub": 100, "estimated_rub": 20}])
    def test_authorized_revenue_metric(self, query_mock):
        response = self.client.get(
            "/api/admin/analytics/metrics",
            params={"metric": "revenue", "start": "2026-01-01", "end": "2026-01-02"},
            headers={"X-Admin-Token": "analytics-test-token"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"][0]["recorded_rub"], 100)
        self.assertEqual(response.json()["data"][0]["estimated_rub"], 20)
        query_mock.assert_called_once_with("revenue", "2026-01-01", "2026-01-02")

    @patch("analytics.admin_api.query")
    def test_invalid_date_is_rejected_before_query(self, query_mock):
        response = self.client.get(
            "/api/admin/analytics/metrics",
            params={"metric": "payments", "start": "not-a-date", "end": "2026-01-02"},
            headers={"X-Admin-Token": "analytics-test-token"},
        )
        self.assertEqual(response.status_code, 400)
        query_mock.assert_not_called()

    @patch("analytics.admin_api.query", return_value=[{"provider":"kie","model":"veo3_lite","usage_unit":"kie_credit","total_usage":35}])
    def test_authorized_provider_usage_metric_is_read_only(self, query_mock):
        response = self.client.get(
            "/api/admin/analytics/metrics",
            params={"metric": "provider_usage", "start": "2026-01-01", "end": "2026-01-02"},
            headers={"X-Admin-Token": "analytics-test-token"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"][0]["total_usage"], 35)
        query_mock.assert_called_once_with("provider_usage", "2026-01-01", "2026-01-02")

    @patch("analytics.admin_api.query", return_value=[{"gross_receipts_rub": 125.01}])
    def test_authorized_tbank_receipts_metric(self, query_mock):
        response = self.client.get(
            "/api/admin/analytics/metrics",
            params={"metric": "tbank_receipts", "start": "2026-01-01", "end": "2026-01-02"},
            headers={"X-Admin-Token": "analytics-test-token"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"], [{"gross_receipts_rub": 125.01}])
        query_mock.assert_called_once_with("tbank_receipts", "2026-01-01", "2026-01-02")

    @patch("analytics.admin_api.query", side_effect=RuntimeError("database detail must not leak"))
    def test_backend_error_does_not_leak_details(self, query_mock):
        response = self.client.get(
            "/api/admin/analytics/metrics",
            params={"metric": "clients"},
            headers={"X-Admin-Token": "analytics-test-token"},
        )
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("database detail", response.text)

    def test_mutation_methods_are_not_registered(self):
        for method in ("post", "put", "patch", "delete"):
            response = getattr(self.client, method)(
                "/api/admin/analytics/metrics",
                headers={"X-Admin-Token": "analytics-test-token"},
            )
            self.assertEqual(response.status_code, 405)


if __name__ == "__main__":
    unittest.main()
