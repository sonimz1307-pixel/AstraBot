"""Synthetic ASGI contract tests; no real authentication or live data."""
import copy
import unittest
from datetime import datetime, timedelta, timezone

import httpx
from seo_conversion_offline import Visit, Payment, Refund, Expense, calculate
from seo_conversion_report_fixture import create_fixture_app


def sample():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    at = start + timedelta(days=1)
    result = calculate(
        [Visit("fixture-person", "video", at)], [],
        [Payment("tbank", "fixture-order", "fixture-person", at, 10000, "applied")],
        observed_from=start, as_of=start+timedelta(days=2),
        refunds=[Refund("tbank", "fixture-refund", "fixture-order", at, 2000, "confirmed")],
        expenses=[Expense("fixture-ledger", "fixture-event", "generation", at,
                          1000, "confirmed", customer="fixture-person")],
    )
    result["identity_mode"] = "explicit_fixture_proof_only"
    result["touch_snapshot"] = {"coverage_verified": False, "missing_or_expired": 0}
    return result


class ReportTests(unittest.IsolatedAsyncioTestCase):
    async def request(self, *, auth=None, loader=None, token=None, suffix="", method="GET", path="/fixture/seo-conversion"):
        if loader is None:
            async def loader():
                return sample()
        app = create_fixture_app(loader=loader, authorize=auth)
        headers = {} if token is None else {"X-Fixture-Auth": token}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://fixture.invalid") as client:
            response = await client.request(method, path+suffix, headers=headers)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        return response

    def authorize(self, request):
        return request.headers.get("X-Fixture-Auth") == "fixture-only-test"

    async def authorized(self, **kw):
        return await self.request(auth=self.authorize, token="fixture-only-test", **kw)

    async def test_default_deny_before_loader(self):
        calls = []
        async def loader():
            calls.append(1)
            return sample()
        for auth, token in ((None, None), (self.authorize, None), (self.authorize, "bad")):
            r = await self.request(auth=auth, token=token, loader=loader)
            self.assertEqual(r.status_code, 403)
        self.assertEqual(calls, [])

    async def test_authorizer_error_does_not_leak(self):
        def broken(request):
            raise RuntimeError("fixture-private-value")
        r = await self.request(auth=broken)
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("fixture-private-value", r.text)

    async def test_success_and_exact_financial_result(self):
        r = await self.authorized()
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertTrue(d["synthetic"])
        self.assertFalse(d["profit_available"])
        self.assertFalse(d["coverage_verified"])
        self.assertNotIn("totals", d)
        self.assertIsNone(d["sources"]["video"]["observed_users"])
        self.assertIsNone(d["sources"]["video"]["buyers"])
        self.assertIsNone(d["sources"]["video"]["provisional_cash_contribution_kopecks"])

    async def test_extra_private_fields_never_exposed(self):
        async def loader():
            d = sample()
            d["private"] = "fixture-secret"
            d["sources"]["video"]["customer_id"] = "fixture-person"
            d["touch_snapshot"]["redis_key"] = "fixture-key"
            return d
        r = await self.authorized(loader=loader)
        self.assertEqual(r.status_code, 200)
        for value in ("fixture-secret", "fixture-person", "fixture-key", "customer_id"):
            self.assertNotIn(value, r.text)

    async def test_inconsistent_totals_rejected(self):
        async def loader():
            d = sample()
            d["totals"]["buyers"] += 1
            return d
        r = await self.authorized(loader=loader)
        self.assertEqual(r.status_code, 503)

    async def test_invalid_refund_and_cost_totals_rejected(self):
        for field in ("observed_refund_kopecks", "observed_generation_kopecks"):
            async def loader():
                d = sample()
                d["sources"]["video"][field] += 1
                return d
            self.assertEqual((await self.authorized(loader=loader)).status_code, 503)

    async def test_missing_feeds_not_zero(self):
        async def loader():
            d = sample()
            d["refunds_included"] = False
            d["expenses_included"] = False
            return d
        r = await self.authorized(loader=loader)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("totals", r.json())
        self.assertIsNone(r.json()["sources"]["video"]["provisional_cash_contribution_kopecks"])
        self.assertIsNone(r.json()["sources"]["video"]["observed_refund_kopecks"])

    async def test_loader_error_generic(self):
        async def loader():
            raise RuntimeError("fixture-sensitive-details")
        r = await self.authorized(loader=loader)
        self.assertEqual(r.status_code, 503)
        self.assertNotIn("fixture-sensitive-details", r.text)

    async def test_arbitrary_date_or_subject_filter_rejected(self):
        for suffix in ("?subject=fixture-a", "?start=2026-01-01", "?source=video"):
            r = await self.authorized(suffix=suffix)
            self.assertEqual(r.status_code, 400)

    async def test_no_write_method(self):
        r = await self.authorized(method="POST")
        self.assertEqual(r.status_code, 405)

    async def test_reject_unsupported_report_mode(self):
        async def loader():
            d = sample()
            d["mode"] = "live"
            return d
        self.assertEqual((await self.authorized(loader=loader)).status_code, 503)


    async def test_dashboard_denies_access_before_loading(self):
        calls = []
        async def loader():
            calls.append(1)
            return sample()
        r = await self.request(path="/fixture/seo-dashboard", loader=loader)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(calls, [])
        self.assertNotIn("Подтверждённые поступления", r.text)

    async def test_dashboard_renders_only_synthetic_aggregates(self):
        r = await self.authorized(path="/fixture/seo-dashboard")
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/html", r.headers["content-type"])
        self.assertIn("Только искусственные данные", r.text)
        self.assertNotIn("70,00 ₽", r.text)
        self.assertIn("Нет данных", r.text)
        self.assertIn("Итоги между источниками не публикуются", r.text)
        self.assertIn("AI-видео", r.text)
        self.assertNotIn("fixture-person", r.text)
        self.assertNotIn("fixture-order", r.text)
        self.assertNotIn("<script", r.text)
        self.assertIn("default-src 'none'", r.headers["content-security-policy"])

    async def test_dashboard_missing_sources_not_zero(self):
        async def loader():
            d = sample()
            d["refunds_included"] = False
            d["expenses_included"] = False
            return d
        r = await self.authorized(path="/fixture/seo-dashboard", loader=loader)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Нет данных", r.text)
        self.assertNotIn("70,00 ₽", r.text)

    async def test_dashboard_rejects_bad_totals_and_filters(self):
        async def loader():
            d = sample()
            d["totals"]["buyers"] += 1
            return d
        r = await self.authorized(path="/fixture/seo-dashboard", loader=loader)
        self.assertEqual(r.status_code, 503)
        self.assertEqual((await self.authorized(path="/fixture/seo-dashboard", suffix="?source=video")).status_code, 400)
        self.assertEqual((await self.authorized(path="/fixture/seo-dashboard", method="POST")).status_code, 405)

    async def test_dashboard_money_keeps_exact_kopecks(self):
        from seo_conversion_dashboard_fixture import money, rate
        self.assertEqual(money(123456789), "1 234 567,89 ₽")
        self.assertEqual(money(-1), "−0,01 ₽")
        self.assertEqual(money(None), "Нет данных")
        self.assertEqual(rate({"observed_users": 0, "buyers": 0}), "Нет данных")
