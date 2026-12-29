"""Synthetic-only HTTP report prototype; not mounted in the production app.

Both fixture representations use the same conservative private projection.

No production auth, DB, Redis configuration or live data reader. Caller
supplies a fixture report loader and explicit synthetic authorizer.
"""
import asyncio
from datetime import datetime
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from telegram_seo_attribution import SEO_SOURCES

BASE_FIELDS = (
    "observed_users", "verified_new_registrations", "known_existing_users",
    "registration_unknown", "registration_after_window", "buyers",
    "confirmed_orders", "gross_confirmed_kopecks",
)
REFUND_FIELDS = (
    "confirmed_refunds", "observed_refund_kopecks",
    "net_after_observed_refunds_kopecks", "fully_refunded_orders",
)
EXPENSE_FIELDS = (
    "observed_generation_kopecks", "observed_payment_fee_kopecks",
    "observed_partner_reward_kopecks", "observed_other_direct_kopecks",
    "confirmed_expenses", "observed_expenses_kopecks",
)
CONTRIBUTION = "provisional_cash_contribution_kopecks"
HEADERS = {"Cache-Control": "no-store, private", "Pragma": "no-cache",
           "X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex, nofollow"}


def _utc_iso(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("invalid cutoff")
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None or dt.utcoffset().total_seconds() != 0:
        raise ValueError("UTC required")
    return dt


def _integer(value, *, signed=False):
    if type(value) is not int or abs(value) > 2**53-1 or (not signed and value < 0):
        raise ValueError("invalid aggregate")
    return value


def project_fixture_report(report):
    """Allowlist the aggregate schema; never return arbitrary source fields.

    All results are explicitly synthetic. Real-data subgroup suppression and
    differencing controls remain a separate required production gate.
    """
    if report["mode"] != "offline_first_observed_tagged_touch":
        raise ValueError("fixture calculation required")
    if report.get("identity_mode") != "explicit_fixture_proof_only":
        raise ValueError("fixture identity mode required")
    snapshot = report["touch_snapshot"]
    if snapshot.get("coverage_verified") is not False:
        raise ValueError("unverified fixture coverage required")
    if _utc_iso(report["observed_from"]) >= _utc_iso(report["as_of"]):
        raise ValueError("invalid period")
    refunds, expenses = report["refunds_included"], report["expenses_included"]
    if type(refunds) is not bool or type(expenses) is not bool:
        raise ValueError("invalid availability")
    if report.get("profit_available") is not False:
        raise ValueError("profit is not verified")
    fields = BASE_FIELDS + (REFUND_FIELDS if refunds else ()) + (EXPENSE_FIELDS if expenses else ())
    if refunds and expenses:
        fields += (CONTRIBUTION,)
    if set(report["sources"]) != set(SEO_SOURCES):
        raise ValueError("invalid source labels")
    rows = {}
    for source in sorted(SEO_SOURCES):
        raw = report["sources"][source]
        row = {f: _integer(raw[f], signed=f == CONTRIBUTION) for f in fields}
        if row["buyers"] > row["observed_users"] or row["buyers"] > row["confirmed_orders"]:
            raise ValueError("invalid buyers")
        if refunds and (
            row["net_after_observed_refunds_kopecks"] != row["gross_confirmed_kopecks"] - row["observed_refund_kopecks"]
            or row["fully_refunded_orders"] > row["confirmed_orders"]
        ):
            raise ValueError("invalid refund totals")
        if expenses and row["observed_expenses_kopecks"] != sum(row[f] for f in EXPENSE_FIELDS[:4]):
            raise ValueError("invalid expense totals")
        if refunds and expenses and row[CONTRIBUTION] != row["net_after_observed_refunds_kopecks"] - row["observed_expenses_kopecks"]:
            raise ValueError("invalid contribution")
        rows[source] = row
    totals = {f: _integer(report["totals"][f], signed=f == CONTRIBUTION) for f in fields}
    if any(totals[f] != sum(row[f] for row in rows.values()) for f in fields):
        raise ValueError("inconsistent aggregate")
    return {
        "ok": True, "kind": "synthetic_seo_conversion", "synthetic": True,
        "timezone": "UTC", "observed_from": report["observed_from"], "as_of": report["as_of"],
        "window_days": 30, "sources": rows, "totals": totals,
        "refunds_included": refunds, "expenses_included": expenses,
        "coverage_verified": False, "profit_available": False,
        "missing_or_expired_touches": _integer(snapshot["missing_or_expired"]),
        "ambiguous_first_touch_users": _integer(report["ambiguous_first_touch_users"]),
    }


def create_fixture_app(*, loader, support_loader=None, authorize=None):
    """ASGI factory for isolated tests only. Deny by default, no runtime mount."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def prevent_caching(request, call_next):
        response = await call_next(request)
        for key, value in HEADERS.items():
            response.headers[key] = value
        return response

    @app.get("/fixture/seo-conversion")
    async def report(request: Request):
        try:
            allowed = authorize is not None and authorize(request) is True
        except Exception:
            allowed = False
        if not allowed:
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        if request.query_params:
            return JSONResponse({"ok": False, "error": "fixed fixture report only"}, status_code=400)
        try:
            data = await asyncio.wait_for(loader(), timeout=2.0)
            support = {} if support_loader is None else await asyncio.wait_for(support_loader(), timeout=2.0)
            from seo_conversion_privacy_fixture import project_private_fixture
            return JSONResponse(project_private_fixture(data, support))
        except Exception:
            return JSONResponse({"ok": False, "error": "fixture report unavailable"}, status_code=503)

    @app.get("/fixture/seo-dashboard")
    async def dashboard(request: Request):
        try:
            allowed = authorize is not None and authorize(request) is True
        except Exception:
            allowed = False
        if not allowed:
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        if request.query_params:
            return JSONResponse({"ok": False, "error": "fixed fixture report only"}, status_code=400)
        try:
            from seo_conversion_dashboard_fixture import render_fixture_report
            data = await asyncio.wait_for(loader(), timeout=2.0)
            support = {} if support_loader is None else await asyncio.wait_for(support_loader(), timeout=2.0)
            return HTMLResponse(render_fixture_report(data, support), headers={
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
                "Referrer-Policy": "no-referrer",
            })
        except Exception:
            return JSONResponse({"ok": False, "error": "fixture report unavailable"}, status_code=503)

    return app
