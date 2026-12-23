"""Protected admin analytics page and read-only FIFO snapshot."""

import os
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse

from analytics.fifo_snapshot import load_fifo_snapshot
from app.services.admin_auth import require_admin_request

router = APIRouter(tags=["admin-analytics"])
NO_STORE = {"Cache-Control": "private, no-store"}


@router.get("/admin/analytics.html", include_in_schema=False)
def admin_analytics_page(request: Request):
    require_admin_request(request)
    return FileResponse(Path(__file__).with_name("admin.html"), media_type="text/html", headers=NO_STORE)


@router.get("/api/admin/analytics/fifo-snapshot")
def get_fifo_snapshot(
    request: Request,
    response: Response,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
):
    require_admin_request(request, x_admin_token)
    directory = os.getenv("NABEX_FIFO_SNAPSHOT_DIR", "").strip()
    if directory:
        try:
            snapshot = load_fifo_snapshot(Path(directory).resolve(strict=True))
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
            pass
        else:
            response.headers.update(NO_STORE)
            return {**snapshot, "synthetic": os.getenv("NABEX_FIFO_SYNTHETIC") == "1"}
    raise HTTPException(status_code=503, detail="FIFO snapshot unavailable", headers=NO_STORE)
