"""Recovery settlement for completed KIE jobs."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

from queue_redis import _queue_key, get_redis
from kie_video_review import create_ticket, ticket_status, user_keyboard
from kie_video_output_moderation import enabled, review_kie_output, verify_kie_output

_REFUND_REASONS = {
    "seedance_video_refund": "seedance_video",
    "seedance_kie_video_refund": "seedance_kie_video",
    "seedance25_video_refund": "seedance25_video",
    "kling45_video_refund": "kling45_video",
    "kling3_kie_refund": "kling3_kie_create",
    "kling3_turbo_refund": "kling3_turbo_create",
    "kling3_motion_kie_refund": "kling3_motion_kie_create",
    "happywan_video_refund": "happywan_video",
    "wan3_video_refund": "wan3_video",
    "veo31_fast_relax_video_refund": "veo31_fast_relax_video",
    "gemini_omni_video_refund": "gemini_omni_video",
    "grok_video_refund": "grok_video",
    "kling_rollback": "kling_hold",
}
_JOB_TTL = 7 * 24 * 3600
_ENQUEUE = """
if #KEYS == 3 then
    local owner = redis.call('GET', KEYS[3])
    if owner and owner ~= ARGV[4] then return -1 end
end
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
redis.call('HSET', KEYS[1], 'payload', ARGV[1], 'phase', 'review')
redis.call('EXPIRE', KEYS[1], ARGV[2])
redis.call('ZADD', KEYS[2], ARGV[3], ARGV[4])
if #KEYS == 3 then redis.call('SET', KEYS[3], ARGV[4], 'EX', ARGV[2]) end
return 1
"""


def _record_key(job_id):
    return _queue_key("kie-recovery-delivery:" + job_id)


def _due_key():
    return _queue_key("kie-recovery-delivery:due")


def _site_owner_key(user_id, generation_id):
    return _queue_key(f"kie-recovery-delivery:site:{int(user_id)}:{UUID(str(generation_id))}")


async def owns_site_archive(user_id, generation_id):
    if not enabled():
        return False
    try:
        key = _site_owner_key(user_id, generation_id)
    except (TypeError, ValueError):
        return False
    return bool(await (await get_redis()).exists(key))


def _archive_charge(user_id, generation_id, reason):
    from billing_db import resolve_billing_user_id, supabase

    owner = int(resolve_billing_user_id(user_id))
    rows = (supabase.table("bot_balance_ledger").select("ref_id,delta_tokens")
            .eq("telegram_user_id", owner).eq("reason", _REFUND_REASONS[reason])
            .eq("meta->>generation_id", generation_id).lt("delta_tokens", 0).limit(2).execute().data or [])
    if len(rows) != 1 or not rows[0].get("ref_id"):
        return None
    return {"charge_ref_id": rows[0]["ref_id"], "charge_tokens": -int(rows[0]["delta_tokens"])}


async def recover_site_archive(job, history):
    if not enabled():
        return None
    url = str(job["source_url"])
    if urlsplit(url).hostname not in {"tempfile.aiquickdraw.com", "files.kie.ai"}:
        return None
    user_id = int(job["user_id"])
    generation_id = str(job["generation_id"])
    if await owns_site_archive(user_id, generation_id):
        return "owned"
    from kie_video_output_moderation import is_toapis_output

    if await is_toapis_output(url):
        return None
    # Legacy archives lack a provider receipt. Hand off only a known KIE
    # source with an original debit linked to this exact generation.
    reasons = {"seedance_kie": "seedance_kie_video_refund", "seedance25": "seedance25_video_refund",
               "wan3": "wan3_video_refund", "google": "gemini_omni_video_refund", "grok": "grok_video_refund"}
    reason = reasons.get(history.get("provider"))
    charge = await asyncio.to_thread(_archive_charge, user_id, generation_id, reason) if reason else None
    if not charge:
        return "needs_review"
    if await queue_result({"user_id": user_id, "generation_id": generation_id, **charge},
                          url, refund_reason=reason, site=True):
        return "owned"
    return None


def _delivery_id(user_id, destination, request):
    return str(uuid5(NAMESPACE_URL, f"nabex:kie-recovery-delivery:{user_id}:{destination}:{request}"))


async def already_queued(job, *, site=False):
    if not enabled():
        return False
    destination = job.get("generation_id") if site else job.get("chat_id")
    source_id = job.get("job_id") or job.get("generation_id")
    if not destination or not source_id or not job.get("user_id"):
        return False
    ref = str(UUID(str(job["charge_ref_id"]))) if job.get("charge_tokens") and job.get("charge_ref_id") else None
    job_id = _delivery_id(job["user_id"], destination, ref or source_id)
    redis = await get_redis()
    return bool(await redis.exists(_record_key(job_id)))


async def queue_result(job, url, *, refund_reason, caption="", site=False):
    """Hand a completed result off before the original queue entry is acknowledged."""
    if not enabled():
        return False
    from kie_video_output_moderation import is_toapis_output

    if await is_toapis_output(url):
        return False
    user_id = int(job["user_id"])
    chat_id = None if site else int(job["chat_id"])
    native = str(job.get("moderation_native") or "")
    generation_id = str(job.get("generation_id") or "") if site else None
    source_id = str(job.get("job_id") or generation_id or "")
    if not source_id or user_id <= 0 or (site and not generation_id) or (not site and chat_id <= 0):
        raise ValueError("Invalid KIE result identity")
    tokens = int(job.get("charge_tokens") or 0)
    ref = str(UUID(str(job.get("charge_ref_id")))) if tokens > 0 else ""
    if tokens > 0 and refund_reason not in _REFUND_REASONS:
        raise ValueError("Unknown KIE debit reason")
    # One paid request retains the same identity through redelivery.
    job_id = _delivery_id(user_id, generation_id or chat_id, ref or source_id)
    payload = {
        "url": url, "owner": user_id, "chat": chat_id, "generation": generation_id,
        "caption": caption, "tokens": tokens, "ref": ref, "reason": refund_reason, "native": native,
        "native_id": source_id if native else None,
    }
    repeat_job = job.get("repeat_job")
    if (not site and isinstance(repeat_job, dict)
            and repeat_job.get("chat_id") == chat_id == user_id == repeat_job.get("user_id")
            and repeat_job.get("provider_kind") == "seedance_kie" and repeat_job.get("seedance_model")):
        payload["repeat_job"] = repeat_job
    if refund_reason == "happywan_video_refund":
        charge = job.get("happywan_charge")
        if isinstance(charge, dict):
            payload["happywan_charge"] = {
                field: charge.get(field) for field in
                ("user_id", "ref_id", "amount", "fingerprint", "model", "resolution", "origin")
            }
    redis = await get_redis()
    key = _record_key(job_id)
    keys = [key, _due_key()]
    if site:
        keys.append(_site_owner_key(user_id, generation_id))
    stored = await redis.eval(
        _ENQUEUE, len(keys), *keys, json.dumps(payload), str(_JOB_TTL), str(time()), job_id,
    )
    if stored == -1:
        raise RuntimeError("A KIE review already owns this generation")
    if stored and site and not native:
        from app.routers import web_workspace_api as web

        web._update_workspace_generation(
            generation_id, {"status": "processing", "provider_video_url": None,
                            "error_code": None, "error_message": None},
        )
    if not stored:
        current = await redis.hget(key, "payload")
        saved = json.loads(current) if current else {}
        # Some providers rotate signatures on a retry. Keep the first saved output.
        if any(saved.get(field) != payload[field] for field in ("owner", "chat", "generation", "tokens", "ref", "reason")):
            raise RuntimeError("KIE result identity conflicts with an existing delivery")
        if site:
            ttl = await redis.ttl(key)
            if ttl > 0 and not await redis.set(keys[-1], job_id, ex=ttl, nx=True):
                if await redis.get(keys[-1]) != job_id:
                    raise RuntimeError("A KIE review already owns this generation")
    return True


def _refund_once(payload):
    from billing_db import add_tokens, resolve_billing_user_id, supabase

    amount = payload["tokens"]
    if not amount or payload["native"] == "kling4":
        return
    owner = int(resolve_billing_user_id(payload["owner"]))
    reason = payload["reason"]
    source = _REFUND_REASONS[reason]
    reference = payload["ref"]
    entry_id = str(uuid5(UUID(reference), "kie-output-moderation-refund"))

    def movements(why):
        return list(supabase.table("bot_balance_ledger").select("delta_tokens")
                    .eq("telegram_user_id", owner).eq("ref_id", reference)
                    .eq("reason", why).limit(2).execute().data or [])

    if movements(source) != [{"delta_tokens": -amount}]:
        raise RuntimeError("Original KIE debit could not be verified")
    prior = movements(reason)
    if not prior:
        meta = {"stage": "kie_output_moderation"}
        try:
            if reason == "happywan_video_refund":
                from happywan_billing import refund_happywan_once

                refund_happywan_once(payload["happywan_charge"], meta=meta)
            elif reason == "kling45_video_refund":
                from kling45_billing import refund_kling45_once

                refund_kling45_once(owner, amount, ref_id=reference, meta=meta)
            elif reason == "wan3_video_refund":
                from wan3_billing import refund_wan3_once

                refund_wan3_once(owner, amount, reason=reason, ref_id=reference, meta=meta)
            else:
                add_tokens(owner, amount, reason=reason, ref_id=reference, ledger_id=entry_id, meta=meta)
        except Exception:
            if movements(reason) != [{"delta_tokens": amount}]:
                raise
    if movements(reason) != [{"delta_tokens": amount}]:
        raise RuntimeError("KIE refund could not be confirmed")
    if reason == "happywan_video_refund":
        from happywan_billing import mark_happywan_refund_reconciled

        mark_happywan_refund_reconciled(reference, stage="moderation_denied")
    if reason == "wan3_video_refund":
        from wan3_billing import mark_wan3_refund_reconciled

        mark_wan3_refund_reconciled(reference, stage="moderation_denied")


async def _notice(payload, text, **kwargs):
    if payload["chat"]:
        from app.services.workspace_worker_jobs import _tg_send_message

        await _tg_send_message(payload["chat"], text, **kwargs)
    elif payload["native"] != "kling4":
        from app.routers import web_workspace_api as web

        web._update_workspace_generation(
            payload["generation"],
            {"error_message": text, "provider_video_url": None},
        )


async def _publish(payload, digest, *, job_id=None):
    if payload["chat"]:
        from app.services.workspace_worker_jobs import _tg_post, _tg_send_message

        # A failed acknowledgement may still mean the video reached Telegram.
        # The delivery state handles that ambiguity without an extra send.
        with TemporaryDirectory(prefix="nabex-kie-tg-delivery-") as directory:
            from kie_video_output_moderation import _fetch_kie_file

            media = Path(directory) / "result.mp4"
            if await _fetch_kie_file(payload["url"], media) != digest:
                raise RuntimeError("The reviewed KIE video changed")
            markup = None
            if job_id and payload.get("reason") == "seedance_video_refund":
                from video_voiceover import telegram_result_keyboard

                markup = await telegram_result_keyboard(
                    chat_id=payload["chat"], user_id=payload["owner"], job_id=job_id,
                    video_url=payload["url"], provider="kie", model="seedance-2.0", reviewed_file=media,
                )
            if repeat_job := payload.get("repeat_job"):
                from telegram_generation_repeat import result_keyboard

                fields = tuple(key for key in repeat_job if key not in {"chat_id", "user_id", "job_id", "provider_kind"})
                markup = await result_keyboard(repeat_job, "seedance_kie", fields, keyboard=markup)
            options = {"reply_markup": markup} if markup else {}
            if media.stat().st_size > 49 * 1024 * 1024:
                await _tg_send_message(payload["chat"], f"{payload['caption']}\n{payload['url']}", **options)
            else:
                await _tg_post("sendVideo", json_payload={
                    "chat_id": payload["chat"], "video": payload["url"], "caption": payload["caption"],
                    **options,
                })
        return
    from app.routers import web_workspace_api as web
    from kie_video_output_moderation import _fetch_kie_file

    row = await asyncio.to_thread(web.get_workspace_generation_row, payload["owner"], payload["generation"])
    if not row or row.get("deleted_at") or row.get("status") in {"cancelled", "failed"}:
        return
    if row.get("status") == "completed" and row.get("storage_path"):
        return
    with TemporaryDirectory(prefix="nabex-kie-archive-delivery-") as directory:
        media = Path(directory) / "result.mp4"
        if await _fetch_kie_file(payload["url"], media) != digest:
            raise RuntimeError("The reviewed KIE video changed")
        size = media.stat().st_size
        upload = asyncio.create_task(asyncio.to_thread(
            web._upload_workspace_video_file, local_path=str(media),
            user_id=payload["owner"], generation_id=payload["generation"], content_type="video/mp4",
        ))
        try:
            result = await asyncio.shield(upload)
        except asyncio.CancelledError:
            await asyncio.gather(upload, return_exceptions=True)
            raise
    await asyncio.to_thread(web._update_workspace_generation, payload["generation"], {
        "status": "completed", "provider_video_url": None, "storage_path": result["storage_path"],
        "file_size_bytes": result.get("file_size_bytes") or size, "mime_type": "video/mp4",
        "completed_at": web._utc_now_iso(), "error_code": None, "error_message": None,
    })


async def _denied(payload, expired=False):
    message = "Срок проверки готового ролика истёк." if expired else "Готовый ролик не прошёл проверку."
    if payload["native"] == "kling4":
        from app.services.kling4_service import rpc

        await asyncio.to_thread(
            rpc, "finish", job_id=payload["native_id"], outcome="failed", result_url=None, error=message,
        )
        return
    if payload["tokens"]:
        message += " Токены возвращены."
    if payload["native"] == "kling-motion":
        from billing_db import supabase

        await asyncio.to_thread(
            lambda: supabase.table("bot_kling_jobs")
            .update({"status": "failed", "out_url": None, "error": message})
            .eq("id", payload["native_id"]).execute()
        )
    if payload["generation"]:
        from app.routers import web_workspace_api as web

        web._update_workspace_generation(
            payload["generation"],
            {"status": "failed", "provider_video_url": None, "storage_path": None,
             "error_code": "moderation_denied", "error_message": message},
        )
    else:
        await _notice(payload, message)


async def settle(redis, job_id):
    """Return True when settled; False when the existing review is still pending."""
    key = _record_key(job_id)
    state = await redis.hgetall(key)
    if not state:
        return True
    payload = json.loads(state["payload"])
    phase = state["phase"]
    if phase in {"sent", "refunded", "delivery_unconfirmed"}:
        return True
    # A previous Telegram send might have reached Telegram even if the HTTP
    # acknowledgement was lost. Never send a second copy or refund in that case.
    if phase == "sending" and payload["chat"]:
        await redis.hset(key, "phase", "delivery_unconfirmed")
        return True
    if phase == "review":
        async def checking(_seconds):
            if not await redis.hget(key, "checking_notice"):
                await _notice(payload, "Проверяем готовое видео")
                await redis.hset(key, "checking_notice", "1")

        decision = await review_kie_output(payload["url"], checking)
        phase = {"approved": "approved", "manual": "manual", "rejected": "refund"}[decision.outcome]
        if phase == "manual":
            await create_ticket(job_id, payload["owner"], decision.seconds, decision.digest)
        await redis.hset(key, mapping={"phase": phase, "digest": decision.digest})
        state["digest"] = decision.digest
    if phase == "manual":
        result = await ticket_status(job_id)
        if result == "pending":
            if not await redis.hget(key, "manual_notice"):
                kwargs = {"reply_markup": user_keyboard(job_id)} if payload["chat"] else {}
                await _notice(payload, "Нужна дополнительная проверка готового видео.", **kwargs)
                await redis.hset(key, "manual_notice", "1")
            return False
        if result == "approved":
            if not await verify_kie_output(payload["url"], state["digest"]):
                result = "changed"
            else:
                phase = "approved"
                await redis.hset(key, "phase", phase)
        if result != "approved":
            phase = "refund"
            await redis.hset(key, mapping={"phase": phase, "expired": "1" if result == "expired" else "0"})
    if phase == "refund":
        await asyncio.to_thread(_refund_once, payload)
        await _denied(payload, await redis.hget(key, "expired") == "1")
        await redis.hset(key, "phase", "refunded")
        return True
    if phase in {"approved", "sending"}:
        await redis.hset(key, "phase", "sending")
        if payload.get("chat") and payload.get("reason") == "seedance_video_refund":
            await _publish(payload, state["digest"], job_id=job_id)
        else:
            await _publish(payload, state["digest"])
        await redis.hset(key, "phase", "sent")
        return True
    raise RuntimeError("Unexpected KIE output phase")


async def consume():
    if not enabled():
        raise RuntimeError("KIE recovery moderation is disabled")
    redis = await get_redis()
    while True:
        for job_id in await redis.zrangebyscore(_due_key(), "-inf", time(), start=0, num=8):
            lock = redis.lock(_record_key(job_id) + ":lease", timeout=720)
            if not await lock.acquire(blocking=False):
                continue
            try:
                if await settle(redis, job_id):
                    await redis.zrem(_due_key(), job_id)
                else:
                    await redis.zadd(_due_key(), {job_id: time() + 15})
            except Exception as exc:
                print(f"KIE_RECOVERY_OUTPUT_RETRY {type(exc).__name__}", flush=True)
                await redis.zadd(_due_key(), {job_id: time() + 30})
            finally:
                await lock.release()
        await asyncio.sleep(3)
