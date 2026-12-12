"""Internal submission coordinator; public generation remains disabled.

Every external operation is injected so tests exercise the sequence without
production credentials, provider requests, or actual token debits.
"""
from __future__ import annotations

import asyncio
import json

from nano_banana_3_billing import (
    BillingConflict, BillingUnconfirmed, CHARGE_REASON, REFUND_REASON,
    prepare_charge, charge_once, require_charge_rpc_contract,
)
from nano_banana_3_kie import build_payload
from nano_banana_3_pricing import verify_quote


async def submit_nb3(*, redis, db, user_id: int, billing_user_id: int,
                     request_id: str, expected_tokens: str, prompt: str,
                     mode: str, resolution: str, aspect_ratio: str,
                     background: str, output_format: str,
                     source_image_urls=(), ensure_generation, enqueue,
                     env=None) -> dict:
    require_charge_rpc_contract()
    # Reference URLs must come from the backend's existing trusted upload
    # pipeline, never directly from an untrusted browser URL field.
    payload = build_payload(prompt, mode=mode, source_image_urls=source_image_urls,
                            resolution=resolution, aspect_ratio=aspect_ratio,
                            background=background, output_format=output_format)
    settings = payload["input"]
    cost = verify_quote(settings["resolution"], expected_tokens, env)
    fingerprint_payload = {"provider": "kie", "model": "nano-banana-3", "mode": mode, "settings": settings}
    charge = prepare_charge(billing_user_id, request_id, cost, fingerprint_payload)
    generation_id = charge.ref_id
    job = {
        "job_id": generation_id, "generation_id": generation_id,
        "user_id": user_id, "billing_user_id": billing_user_id,
        "provider": CHARGE_REASON, "model": payload["model"],
        "kind": "workspace_image_run", "mode": mode,
        "prompt": settings["prompt"], "run_prompt": settings["prompt"],
        "resolution": settings["resolution"], "aspect_ratio": settings["aspect_ratio"],
        "background": settings["background"], "output_format": settings["output_format"],
        "source_image_urls": settings["image_input"],
        "charge_tokens": cost, "charge_ref_id": charge.ref_id, "charge_reason": CHARGE_REASON,
        "charge_fingerprint": charge.fingerprint, "refund_reason": REFUND_REASON,
        "origin": "workspace_image",
    }
    # Store immutable intent before touching the ledger. A failed write/read
    # cannot authorize a debit. The stored manifest includes a stable job ID
    # and binds retries to precisely the original settings and account.
    key = "astrabot:nb3:intent:" + generation_id
    manifest = json.dumps(job, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    try:
        inserted = await redis.set(key, manifest, nx=True)
        existing = manifest if inserted else await redis.get(key)
    except Exception as exc:
        raise BillingUnconfirmed("Unable to persist submission intent") from exc
    if isinstance(existing, bytes):
        existing = existing.decode("utf-8")
    if existing is None:
        raise BillingUnconfirmed("Submission intent missing")
    if existing != manifest:
        raise BillingConflict("Request ID already reserved for different settings")
    # Callback must create/read an owned generation row using the stable ID,
    # verify model and status, and never overwrite a terminal record.
    row = await ensure_generation(job)
    if not isinstance(row, dict) or str(row.get("id")) != generation_id:
        raise BillingUnconfirmed("Generation record not verified")
    if str(row.get("user_id")) != str(user_id) or row.get("provider") != CHARGE_REASON:
        raise BillingConflict("Generation record ownership mismatch")
    if row.get("status") in {"completed", "failed"}:
        return {"generation_id": generation_id, "status": row["status"]}
    if row.get("status") not in {"queued", "processing"}:
        raise BillingUnconfirmed("Generation record has unexpected status")
    await asyncio.to_thread(charge_once, db, charge)
    # Queue dedupe uses generation_id and never expires. If the enqueue
    # response is lost, the exact same request can be retried. Never refund
    # here: uncertain queue state is not proof of provider failure.
    await enqueue(job)
    return {"generation_id": generation_id, "status": "queued", "tokens_required": cost}
