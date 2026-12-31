import logging
import os
import time
from typing import Any, Dict
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from tg_update_queue import enqueue_tg_update_job, get_tg_update_queue_stats
from telegram_update_metrics import format_webhook_enqueue_timing


app = FastAPI(title="AstraBot Telegram Webhook")
logger = logging.getLogger(__name__)

WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
TG_UPDATE_QUEUE_NAME = (os.getenv("TG_UPDATE_QUEUE_NAME", "tg_update") or "tg_update").strip()


@app.get("/health")
async def health() -> Dict[str, Any]:
    return {"ok": True, "service": "tg_webhook", "queue": TG_UPDATE_QUEUE_NAME}


@app.get("/queue/health")
async def queue_health() -> Dict[str, Any]:
    """Operational endpoint for Render/manual checks."""
    try:
        return await get_tg_update_queue_stats(queue_name=TG_UPDATE_QUEUE_NAME)
    except Exception as exc:
        logger.error(
            "Telegram queue health check failed error_type=%s",
            type(exc).__name__,
        )
        return JSONResponse(
            status_code=503,
            content={"ok": False, "error": "queue_unavailable", "queue_name": TG_UPDATE_QUEUE_NAME},
        )


@app.post("/webhook/{secret}")
async def telegram_webhook(secret: str, request: Request):
    """Fast Telegram entrypoint: accept update, enqueue to Redis, return quickly."""
    if secret != WEBHOOK_SECRET:
        return Response(status_code=403)

    try:
        update = await request.json()
    except Exception:
        return Response(status_code=400)

    if not isinstance(update, dict):
        return Response(status_code=400)

    update_id = update.get("update_id")
    job_id = f"tg_update:{update_id}" if update_id is not None else f"tg_update:{uuid4()}"

    job = {
        "job_id": job_id,
        "kind": "tg_update",
        "update_id": update_id,
        "update": update,
        "received_ts": time.time(),
        "source": "tg_webhook.py",
    }

    enqueue_started = time.perf_counter()
    try:
        await enqueue_tg_update_job(job, queue_name=TG_UPDATE_QUEUE_NAME)
    except Exception as exc:
        enqueue_ms = (time.perf_counter() - enqueue_started) * 1000.0
        print(format_webhook_enqueue_timing(update, enqueue_ms, "error"), flush=True)
        logger.error(
            "Telegram webhook enqueue failed job_id=%s error_type=%s",
            job_id,
            type(exc).__name__,
        )
        # Telegram will retry when webhook returns a 5xx response.
        return Response(status_code=503)

    enqueue_ms = (time.perf_counter() - enqueue_started) * 1000.0
    print(format_webhook_enqueue_timing(update, enqueue_ms, "success"), flush=True)
    return {"ok": True, "queued": True, "job_id": job_id}
