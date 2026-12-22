"""Isolated Nano Banana 3 form validation. Run from repo root with
python -m uvicorn nb3_preview_server:app --app-dir tests --host 127.0.0.1 --port 8765
and open /?nb3_preview=1. Prices are synthetic and never used for billing.
"""
import os
from pathlib import Path
from fastapi.middleware.cors import CORSMiddleware

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from nano_banana_3_pricing import NanoBanana3QuoteMismatch, configured_tariffs
from nano_banana_3_request import parse_request

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
staging = os.getenv("RENDER_SERVICE_ID") == "srv-dce58d29lscs73eimkr0"
if staging:
    if os.getenv("NABEX_STAGING_GENERATION_DISABLED") != "1":
        raise RuntimeError("Staging generation guard required")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["https://nabex-gpt-image26-staging-fqw8.onrender.com"],
        allow_methods=["GET", "POST"],
        allow_headers=["X-NB3-Preview"],
    )
else:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.get("/api/workspace/health")
async def health():
    return {"ok": True, "preview": "nano-banana-3", "generation_enabled": False}



PRICES = {"NABEX_NB3_TOKENS_1K": "2", "NABEX_NB3_TOKENS_2K": "3",
          "NABEX_NB3_TOKENS_4K": "5", "NABEX_NB3_TOKENS_8K": "9"}


@app.middleware("http")
async def restrict_preview_connections(request: Request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = "connect-src 'self'; form-action 'self'"
    return response


@app.get("/api/workspace/image/nano-banana-3/tariffs")
async def tariffs():
    return {"available": True, "generation_enabled": False, "preview_validation": True,
            "tokens": configured_tariffs(PRICES)}


@app.post("/api/workspace/image/nano-banana-3/validate")
async def validate(request: Request):
    if request.headers.get("x-nb3-preview") != "validate":
        raise HTTPException(403, "Preview header required")
    try:
        async with request.form(max_files=14, max_fields=20) as form:
            if form.get("provider") != "nano_banana_3":
                raise ValueError("Invalid provider")
            settings, refs = await parse_request(form, env=PRICES)
    except NanoBanana3QuoteMismatch as exc:
        raise HTTPException(409, "Quote changed") from exc
    except ValueError as exc:
        raise HTTPException(422, "Invalid form or image") from exc
    return {"validated": True, "request_id": settings["request_id"],
            "references": len(refs), "tokens": int(settings["expected_tokens"])}


if not staging:
    app.mount("/", StaticFiles(directory=Path(__file__).resolve().parents[1] / "web_workspace_frontend",
                           html=True))

if staging:
    @app.get("/staging/kling45/acceptance")
    async def kling45_acceptance():
        import io
        import sys
        import unittest
        import asyncio
        from kling45_staging import validate_environment

        validate_environment({**os.environ, "KLING45_STAGING_ONLY": "1"})
        def check():
            suite = unittest.defaultTestLoader.discover(
                str(Path(__file__).parent), pattern="test_kling45_staging.py"
            )
            result = unittest.TextTestRunner(stream=io.StringIO()).run(suite)
            if not result.wasSuccessful() or result.testsRun != 7:
                raise HTTPException(503, "Synthetic Kling acceptance failed")
            return {"model": "Kling 4.5", "tests_passed": result.testsRun,
                    "revision": os.environ.get("RENDER_GIT_COMMIT"),
                    "synthetic_only": True, "paid_generation_enabled": False}

        return await asyncio.to_thread(check)
