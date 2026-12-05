"""Read-only HTTP API for the NABEX admin analytics interface."""
from datetime import date
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request

from app.services.admin_auth import require_admin_request
from analytics.mcp_server import METRICS, query

ALLOWED_METRICS = METRICS | {"clients"}

router = APIRouter(prefix="/api/admin/analytics", tags=["admin-analytics"])


@router.get("/metrics")
def get_admin_analytics_metrics(
    request: Request,
    metric: str = Query(..., min_length=1, max_length=64),
    start: Optional[str] = Query(default=None, max_length=10),
    end: Optional[str] = Query(default=None, max_length=10),
    x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    """Return allowlisted aggregate analytics; never mutate payments or balances."""
    require_admin_request(request, x_admin_token)
    try:
        if metric not in ALLOWED_METRICS:
            raise ValueError("Unsupported metric")
        if metric == "clients":
            if start is not None or end is not None:
                raise ValueError("Client snapshot does not accept dates")
            return {"metric": metric, "data": query(metric)}
        if start is None or end is None:
            raise ValueError("Start and end dates are required")
        # Validate ISO dates at the HTTP boundary; query() enforces the metric
        # allowlist and the stricter 31-day HTTP API period limit.
        start_date = date.fromisoformat(start)
        end_date = date.fromisoformat(end)
        if not 1 <= (end_date - start_date).days <= 31:
            raise ValueError("Period must be 1–31 days")
        return {"metric": metric, "data": query(metric, start, end)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except RuntimeError:
        raise HTTPException(status_code=503, detail="Analytics temporarily unavailable") from None
