from __future__ import annotations

import asyncio
import os
from typing import Any, Awaitable, Callable, Dict
from uuid import NAMESPACE_URL, uuid4, uuid5

from billing_db import ensure_user_row
from kling45_first_attempt import DURATION, MAX_TOKENS, RESOLUTION, FirstAttemptRejected, kling45_1080p_enabled, kling45_generation_allowed, kling45_public_enabled, reserve_first_attempt, validate_public_generation
from kling45_kie import normalize_kling45_prompt
from kling45_billing import (
    Kling45InsufficientBalanceError,
    charge_kling45_once,
    refund_kling45_once,
)
from kling45_pricing import calculate_kling45_price, normalize_kling45_price_duration, normalize_kling45_price_resolution
from queue_redis import enqueue_reliable_job, get_redis, reliable_job_was_enqueued


def kling45_telegram_enabled() -> bool:
    """Require both the feature switch and explicit DB/billing readiness approval."""
    feature_enabled = os.getenv("KLING45_TG_ENABLED", "0").strip().lower() in {"1", "true", "yes"}
    billing_ready = os.getenv("KLING45_TG_BILLING_READY", "0").strip().lower() in {"1", "true", "yes"}
    return feature_enabled and billing_ready


async def handle_kling45_wait_prompt(
    *,
    chat_id: int,
    user_id: int,
    incoming_text: str,
    message_id: int = 0,
    st: Dict[str, Any],
    deps: Dict[str, Any],
) -> bool:
    if str(st.get("mode") or "") != "kling45_wait_prompt":
        return False

    tg_send_message: Callable[..., Awaitable[Any]] = deps["tg_send_message"]
    main_menu = deps["_main_menu_for"]
    set_mode = deps["_set_mode"]
    now = deps["_now"]
    clear_state = deps["sb_clear_user_state"]
    text = str(incoming_text or "").strip()

    if deps.get("_is_nav_or_menu_text") and deps["_is_nav_or_menu_text"](text):
        return True
    if not text:
        return True
    try:
        text = normalize_kling45_prompt(text)
    except Exception as exc:
        await tg_send_message(
            chat_id,
            f"Проверь prompt Kling 4.5: {exc}",
            reply_markup=main_menu(user_id),
        )
        return True
    if not kling45_telegram_enabled():
        await tg_send_message(
            chat_id,
            "Kling 4.5 пока проходит закрытую проверку. Запуск генераций ещё не включён.",
            reply_markup=main_menu(user_id),
        )
        set_mode(chat_id, user_id, "chat")
        return True

    if chat_id != user_id or not kling45_generation_allowed(user_id):
        set_mode(chat_id, user_id, "chat")
        st.pop("kling45_settings", None)
        clear_state(user_id)
        await tg_send_message(chat_id, "Доступ к закрытому пилоту Kling 4.5 ограничен.",
                              reply_markup=main_menu(user_id))
        return True

    settings = st.get("kling45_settings") if isinstance(st.get("kling45_settings"), dict) else {}
    try:
        duration = normalize_kling45_price_duration(settings.get("duration") or DURATION)
        resolution = normalize_kling45_price_resolution(settings.get("resolution") or RESOLUTION)
        tokens = calculate_kling45_price(resolution, duration)
    except (TypeError, ValueError) as exc:
        await tg_send_message(chat_id, f"Проверь параметры Kling 4.5: {exc}", reply_markup=main_menu(user_id))
        return True

    public = kling45_public_enabled()
    repeat_id = deps.get("repeat_id")
    if deps.get("repeat_authorize") and not await deps["repeat_authorize"]("Kling 4.5", tokens):
        return True
    if public and not repeat_id and (type(message_id) is not int or message_id <= 0):
        await tg_send_message(chat_id, "Не удалось определить сообщение. Отправьте промпт ещё раз.",
                              reply_markup=main_menu(user_id))
        return True
    if public:
        request_key = f"nabex:kling45:telegram:{chat_id}:{'repeat-' + repeat_id if repeat_id else message_id}"
        job_id = str(uuid5(NAMESPACE_URL, request_key + ":job"))
        ref_id = str(uuid5(NAMESPACE_URL, request_key + ":charge"))
    else:
        job_id, ref_id = str(uuid4()), str(uuid4())
    charge = None
    max_tokens = 20 if kling45_1080p_enabled() and resolution == "1080p" else MAX_TOKENS
    queue_name = str(deps.get("queue_name") or os.getenv("KLING45_QUEUE_NAME", "kling45"))
    try:
        quote = dict(duration=duration, resolution=resolution, max_tokens=max_tokens)
        if public:
            from billing_db import get_balance

            validate_public_generation(user_id, **quote)
            balance = await asyncio.to_thread(get_balance, user_id)
            if balance < tokens:
                await tg_send_message(chat_id, f"Недостаточно токенов для Kling 4.5. Нужно: {tokens}, баланс: {balance}.",
                                      reply_markup=main_menu(user_id))
                return True
            # Suppress redelivery of this message across worker processes. Different
            # messages have independent keys and can each enqueue a generation.
            redis = await get_redis(queue_name)
            if not await redis.set(request_key, job_id, nx=True, ex=7 * 24 * 60 * 60):
                return True
        else:
            await reserve_first_attempt(await get_redis(queue_name), user_id, job_id, **quote)
    except FirstAttemptRejected as exc:
        await tg_send_message(chat_id, str(exc), reply_markup=main_menu(user_id))
        return True
    except Exception:
        await tg_send_message(chat_id, "Kling 4.5 недоступен. Списание не выполнялось.",
                              reply_markup=main_menu(user_id))
        return True
    try:
        await asyncio.to_thread(ensure_user_row, int(user_id))
        charge = await asyncio.to_thread(
            charge_kling45_once,
            int(user_id),
            int(tokens),
            ref_id=ref_id,
            meta={"origin": "telegram", "job_id": job_id, "model": "Kling 4.5 Preview",
                  "resolution": resolution, "duration": duration},
        )
        job = {
            "job_id": job_id,
            "kind": "tg_kling45_video_run",
            "chat_id": int(chat_id),
            "user_id": int(user_id),
            "prompt": text,
            "duration": int(duration),
            "resolution": resolution,
            "aspect_ratio": str(settings.get("aspect_ratio") or "16:9"),
            "charge_tokens": int(tokens),
            "charge_ref_id": ref_id,
            "provider": "kie",
            "model": "kling-4.5-preview",
            "origin": "telegram",
        }
        await enqueue_reliable_job(job, queue_name=queue_name, dedupe_ttl_sec=0)
    except Kling45InsufficientBalanceError as exc:
        await tg_send_message(
            chat_id,
            f"Недостаточно токенов для Kling 4.5. Нужно: {exc.required}, баланс: {exc.balance}.",
            reply_markup=main_menu(user_id),
        )
        return True
    except Exception as exc:
        if charge is not None:
            try:
                proof = await reliable_job_was_enqueued(queue_name=queue_name, job_id=job_id)
            except Exception:
                proof = None
            if proof is not False:
                await tg_send_message(
                    chat_id,
                    "Kling 4.5: не удалось подтвердить постановку в очередь. Списание сохранено для сверки; повторно запускать задачу не нужно.",
                    reply_markup=main_menu(user_id),
                )
                set_mode(chat_id, user_id, "chat")
                st.pop("kling45_settings", None)
                st["ts"] = now()
                clear_state(user_id)
                return True
            refunded = await asyncio.to_thread(
                refund_kling45_once,
                int(user_id),
                int(tokens),
                ref_id=ref_id,
                meta={"origin": "telegram", "job_id": job_id, "stage": "enqueue_failed",
                      "error": str(exc)[:300]},
            )
            if not refunded:
                await tg_send_message(
                    chat_id,
                    "Kling 4.5: очередь не подтвердила задачу, а возврат ещё не подтверждён. Повторно не запускай — операция отправлена на сверку.",
                    reply_markup=main_menu(user_id),
                )
                set_mode(chat_id, user_id, "chat")
                return True
        else:
            message = str(exc).lower()
            if "unconfirmed" in message or "outcome" in message or "reconcile" in message:
                await tg_send_message(
                    chat_id,
                    "Kling 4.5: результат финансовой операции пока не подтверждён. Не повторяй запуск — требуется сверка.",
                    reply_markup=main_menu(user_id),
                )
            else:
                await tg_send_message(
                    chat_id,
                    "Не удалось подготовить Kling 4.5. Списание не подтверждено.",
                    reply_markup=main_menu(user_id),
                )
            return True

        await tg_send_message(chat_id, "Не удалось поставить Kling 4.5 в очередь. Токены возвращены.",
                              reply_markup=main_menu(user_id))
        set_mode(chat_id, user_id, "chat")
        return True

    await tg_send_message(
        chat_id,
        f"⏳ Kling 4.5 поставлен в очередь. {resolution} · {duration} сек. · {tokens} ток.",
        reply_markup=main_menu(user_id),
    )
    set_mode(chat_id, user_id, "chat")
    st.pop("kling45_settings", None)
    st["ts"] = now()
    clear_state(user_id)
    return True
