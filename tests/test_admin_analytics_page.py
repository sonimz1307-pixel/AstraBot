"""Static contract tests for the NABEX admin analytics dashboard page."""
from pathlib import Path
import unittest


class AdminAnalyticsPageTests(unittest.TestCase):
    def test_dashboard_has_authenticated_read_only_api_calls(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("/api/admin/analytics/metrics", html)
        self.assertIn("credentials:'same-origin'", html)
        self.assertIn("Нет действующей административной сессии", html)
        self.assertNotIn("X-Admin-Token", html)
        self.assertNotIn("admin_token=", html)

    def test_theme_switch_and_responsive_layout_exist(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("data-theme=light", html)
        self.assertIn("data-theme=dark", html)
        self.assertIn("nabex-admin-theme", html)
        self.assertIn("@media(max-width:560px)", html)

    def test_estimates_are_not_labelled_as_actual_provider_invoices(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("Оценка расходов провайдеров", html)
        self.assertIn("Не является подтверждённым счётом провайдера", html)
        self.assertIn("recorded_rub", html)
        self.assertIn("estimated_provider_usd", html)

    def test_page_uses_only_get_for_financial_api(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("method:'GET'", html)
        self.assertNotIn("method:'POST'", html)
        self.assertNotIn("method:'PUT'", html)
        self.assertNotIn("method:'PATCH'", html)
        self.assertNotIn("method:'DELETE'", html)


if __name__ == "__main__":
    unittest.main()
