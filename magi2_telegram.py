"""MAGI-2 entry and confirmation in a private Telegram chat."""

import asyncio
import io
import json
import re
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from starlette.datastructures import FormData, Headers, UploadFile

from billing_db import get_balance
import magi2_toapis as magi
import muse_video2_toapis as muse
import magi2_workspace as workspace
from queue_redis import get_redis
from telegram_generation_repeat import magi2_completed_markup as completed_repeat_markup, magi2_result_key as _repeat_key

MENU_LABEL = "🎬 MAGI‑2"
_PROMPT_PREFIX = "MAGI‑2 · запрос на "
_PROMPT_PREFIX_25 = "MAGI‑2.5 · запрос на "
_MUSE_PROMPT_PREFIX = "Muse Video 2 · запрос на "
_DRAFT_TTL = 3600
_REPEAT_EDIT = "MAGI · изменение повтора "
_INSTRUCTIONS = (
    "MAGI‑2 создаёт видео из текста или стартового кадра. Выберите длительность. "
    "Для любой длительности от 4 до 30 секунд используйте /magi2 5 1080p ваш промпт. "
    "Доступны 720p, 1080p и 4K с апскейлом. Формат кадра 9:16."
)


def _choice_keyboard():
    return {"inline_keyboard": [[
        {"text": f"{seconds} сек. · {magi.token_price(seconds)} ток.", "callback_data": f"magi2:duration:{seconds}"}
        for seconds in (5, 10, 15)
    ]]}


def _muse_duration_keyboard():
    return {"inline_keyboard": [[
        {
            "text": f"{seconds} сек. · {muse.token_price(seconds)} токена",
            "callback_data": f"magi2:muse_duration:{seconds}",
        }
        for seconds in (5, 10)
    ]]}


def _muse_resolution_keyboard(seconds):
    return {"inline_keyboard": [[
        {
            "text": resolution,
            "callback_data": f"magi2:muse_resolution:{seconds}:{resolution}",
        }
        for resolution in muse.EXPORT_RESOLUTIONS
    ]]}


async def _ask_for_muse_prompt(send, user_id, seconds, resolution):
    await send(user_id, f"{_MUSE_PROMPT_PREFIX}{seconds} сек. · {resolution}\n"
                        f"Стоимость: {muse.token_price(seconds)} ток.\n"
                        "Ответьте описанием видео или пришлите стартовый кадр с описанием.",
               reply_markup={"force_reply": True})


def _draft_key(user_id, nonce):
    return f"nabex:magi2:telegram:{user_id}:{nonce}"


async def _load_repeat(user_id, generation_id):
    redis = await get_redis()
    raw = await redis.get(_repeat_key(user_id, generation_id))
    return json.loads(raw) if raw else None


async def _show_quote(user_id, nonce, draft, send):
    seconds, resolution = draft["duration"], draft["resolution"]
    model = draft.get("model", magi.MODEL)
    is_25 = model == magi.MODEL_25
    if is_25 and not workspace.magi25_enabled():
        await send(user_id, "MAGI‑2.5 пока недоступен.")
        return
    if model == muse.MODEL:
        label = muse.LABEL
        price = muse.token_price(seconds)
    elif is_25:
        label = "MAGI‑2.5"
        price = magi.magi25_price(seconds, draft.get("reference_ms", 0))
    else:
        label = "MAGI‑2"
        price = magi.token_price(seconds, model=model)
    balance = await asyncio.to_thread(get_balance, user_id)
    if balance < price:
        await send(user_id, f"{label} · {seconds} сек. · {resolution}\n"
                            f"Стоимость: {price} ток. Баланс NABEX: {balance} ток. Недостаточно токенов.")
        return
    redis = await get_redis()
    await redis.set(_draft_key(user_id, nonce), json.dumps({**draft, "price": price}), ex=_DRAFT_TTL, nx=True)
    await send(user_id, f"{label} · {seconds} сек. · {resolution}\n"
                        f"Стоимость: {price} ток.\nБаланс NABEX: {balance} ток.",
               reply_markup={"inline_keyboard": [[
                   {"text": f"Запустить за {price} ток.", "callback_data": f"magi2:run:{nonce}"},
               ]]})


def _private_ids(message, actor):
    chat = message.get("chat") or {}
    user_id = int(actor.get("id") or 0)
    return user_id if chat.get("type") == "private" and chat.get("id") == user_id and user_id > 0 else None


async def _video_file(file_id):
    from main import tg_download_file_bytes, tg_get_file_path

    raw = await tg_download_file_bytes(await tg_get_file_path(file_id))
    if not 0 < len(raw) <= 20 * 1024 * 1024:
        raise ValueError("Видеореференс должен быть до 20 МБ.")
    return UploadFile(io.BytesIO(raw), filename="reference.mp4", headers=Headers({"content-type": "video/mp4"}))


async def handle_message(message, send):
    web_data = (message.get("web_app_data") or {}).get("data")
    if isinstance(web_data, str):
        try:
            settings = json.loads(web_data)
        except ValueError:
            settings = None
        if isinstance(settings, dict) and settings.get("action") == "open_muse_video2":
            user_id = _private_ids(message, message.get("from") or {})
            if user_id is not None:
                if not muse.enabled():
                    await send(user_id, "Muse Video 2 пока недоступна.")
                    return True
                seconds = settings.get("duration")
                resolution = settings.get("resolution") or muse.RESOLUTION
                try:
                    muse.token_price(seconds)
                    if resolution not in muse.EXPORT_RESOLUTIONS:
                        raise ValueError("Выберите экспорт 720p, 1080p или 4K.")
                except ValueError as exc:
                    await send(user_id, str(exc))
                else:
                    await _ask_for_muse_prompt(send, user_id, seconds, resolution)
            return True
        if isinstance(settings, dict) and settings.get("action") == "open_magi2":
            user_id = _private_ids(message, message.get("from") or {})
            if user_id is not None:
                model = settings.get("model", magi.MODEL)
                if model not in (magi.MODEL, magi.MODEL_25):
                    await send(user_id, "Выберите версию MAGI в панели.")
                    return True
                if model == magi.MODEL_25:
                    if not workspace.magi25_enabled():
                        await send(user_id, "MAGI‑2.5 пока недоступен.")
                        return True
                try:
                    seconds = settings.get("duration")
                    resolution = settings.get("resolution")
                    magi.token_price(seconds)
                    magi.validate_export_resolution(resolution)
                except ValueError:
                    await send(user_id, "Выберите длительность от 4 до 30 секунд и разрешение 720p, 1080p или 4K.")
                else:
                    await _ask_for_prompt(send, user_id, seconds, resolution, model)
            return True
    text = str(message.get("text") or message.get("caption") or "").strip()
    parts = text.split(maxsplit=1)
    command_name = parts[0].split("@", 1)[0] if parts else ""
    command = command_name in ("/magi2", "/magi25", "/muse2")
    model = magi.MODEL_25 if command_name == "/magi25" or parts == ["/start", "magi25"] else magi.MODEL
    start_magi2 = parts in (["/start", "magi2"], ["/start", "magi25"])
    reply = message.get("reply_to_message") or {}
    reply_text = str(reply.get("text") or "")
    edit_match = (reply.get("from") or {}).get("is_bot") and re.match(
        re.escape(_REPEAT_EDIT) + r"([0-9a-f-]{32,36})\n", reply_text,
    )
    prefix = _PROMPT_PREFIX_25 if reply_text.startswith(_PROMPT_PREFIX_25) else _PROMPT_PREFIX
    reply_prompt = (reply.get("from") or {}).get("is_bot") and re.match(
        re.escape(prefix) + r"(\d+) сек\.(?: · (720p|1080p|4K))?", reply_text,
    )
    if reply_prompt and not command and not start_magi2 and prefix == _PROMPT_PREFIX_25:
        model = magi.MODEL_25
    muse_reply = (reply.get("from") or {}).get("is_bot") and re.match(
        re.escape(_MUSE_PROMPT_PREFIX) + r"(5|10) сек\.(?: · (720p|1080p|4K))?", reply_text,
    )
    is_muse = command_name == "/muse2" or bool(muse_reply) or parts == ["/start", "muse2"]
    if is_muse:
        model = muse.MODEL
        reply_prompt = muse_reply
    if not (command or start_magi2 or reply_prompt or edit_match or is_muse or text == MENU_LABEL):
        return False
    user_id = _private_ids(message, message.get("from") or {})
    if user_id is None:
        return True
    if is_muse and not muse.enabled():
        await send(user_id, "Muse Video 2 пока недоступна.")
        return True
    if is_muse and (parts == ["/start", "muse2"] or (command and len(parts) == 1)):
        await send(user_id, "Muse Video 2 со звуком. Выберите длительность ролика.",
                   reply_markup=_muse_duration_keyboard())
        return True
    original = None
    if edit_match and not (command or start_magi2):
        original = await _load_repeat(user_id, edit_match[1])
        if not original:
            await send(user_id, "Этот запуск уже недоступен для повтора.")
            return True
        model = original.get("model", magi.MODEL)
    if model == magi.MODEL_25 and not workspace.magi25_enabled():
        await send(user_id, "MAGI‑2.5 пока недоступен.")
        return True
    if start_magi2 or text == MENU_LABEL or (command and len(parts) == 1):
        if model == magi.MODEL_25:
            await send(user_id, "MAGI‑2.5 · экспорт 720p, 1080p или 4K (апскейл). Отправьте /magi25 5 и описание видео. "
                                "Выберите от 4 до 30 секунд. Можно приложить стартовый кадр.")
            return True
        await send(user_id, _INSTRUCTIONS, reply_markup=_choice_keyboard())
        return True
    try:
        default_resolution = muse.RESOLUTION if is_muse else "1080p"
        resolution = default_resolution
        if command:
            arguments = parts[1].split(maxsplit=2)
            seconds = int(arguments[0])
            if len(arguments) >= 2 and arguments[1] in magi.EXPORT_RESOLUTIONS:
                resolution, prompt = arguments[1], arguments[2] if len(arguments) == 3 else ""
            else:
                prompt = parts[1].partition(" ")[2].strip()
        elif original:
            seconds, resolution = original["duration"], original["resolution"]
            prompt = text or original["prompt"]
        else:
            seconds = int(reply_prompt[1])
            resolution = reply_prompt[2] or default_resolution
            prompt = text
        photo = (message.get("photo") or [None])[-1]
        mode = "image_to_video" if photo else "text_to_video"
        if is_muse:
            muse.validate_options(prompt, mode, seconds, "9:16", resolution)
        else:
            magi.validate_options(prompt, mode, seconds, "9:16", model=model)
        if photo and int(photo.get("file_size") or 0) > 10 * 1024 * 1024:
            raise ValueError("Стартовый кадр должен быть до 10 МБ.")
    except (IndexError, ValueError):
        if is_muse:
            await send(user_id, "Muse Video 2: выберите 5 или 10 секунд, добавьте описание и при необходимости фото до 10 МБ.")
            return True
        await send(user_id, "Укажите длительность от 4 до 30 секунд и промпт до 8000 символов. "
                            "Фото должно быть до 10 МБ.", reply_markup=_choice_keyboard())
        return True
    video = message.get("video") or message.get("document")
    reference_ms = 0
    if video:
        if model != magi.MODEL_25 or not str(video.get("mime_type", "video/mp4" if message.get("video") else "")).startswith("video/"):
            await send(user_id, "Для видеореференса выберите MAGI-2.5 и приложите видео.")
            return True
        if not video.get("file_id") or video.get("file_size", 0) > 20 * 1024 * 1024:
            await send(user_id, "Выберите видео до 20 МБ.")
            return True
        try:
            attachment = await _video_file(video["file_id"])
            try:
                reference_ms = await workspace._reference_duration_ms(attachment)
            finally:
                await attachment.close()
        except (ValueError, RuntimeError, HTTPException):
            await send(user_id, "Не удалось прочитать видеореференс. Выберите другой файл.")
            return True
    nonce = uuid5(NAMESPACE_URL, f"nabex:magi2:telegram:{user_id}:{message['message_id']}").hex
    draft = {"duration": seconds, "prompt": prompt, "resolution": resolution,
             "photo": photo.get("file_id") if photo else None}
    if original and not photo and not video:
        draft["photo"] = original.get("photo")
        if original.get("video_file_id"):
            draft.update(video_file_id=original["video_file_id"], reference_ms=original["reference_ms"])
    if video:
        draft.update(video_file_id=video["file_id"], reference_ms=reference_ms)
    if model != magi.MODEL:
        draft["model"] = model
    await _show_quote(user_id, nonce, draft, send)
    return True


async def _ask_for_prompt(send, user_id, seconds, resolution, model=magi.MODEL):
    prefix = _PROMPT_PREFIX_25 if model == magi.MODEL_25 else _PROMPT_PREFIX
    await send(user_id, f"{prefix}{seconds} сек. · {resolution}\n"
                        f"Стоимость: {magi.token_price(seconds, model=model)} ток.\n"
                        "Ответьте описанием видео или пришлите стартовый кадр с описанием.",
               reply_markup={"force_reply": True})


async def handle_callback(callback, send, download_photo):
    data = str(callback.get("data") or "")
    if not data.startswith("magi2:"):
        return False
    user_id = _private_ids(callback.get("message") or {}, callback.get("from") or {})
    if user_id is None:
        return True
    if data.startswith(("magi2:muse_duration:", "magi2:muse_resolution:")):
        if not muse.enabled():
            await send(user_id, "Muse Video 2 пока недоступна.")
            return True
        _, action, selection = data.split(":", 2)
        duration, separator, resolution = selection.partition(":")
        if duration not in {"5", "10"}:
            return True
        seconds = int(duration)
        if action == "muse_duration" and not separator:
            await send(user_id, f"Muse Video 2 · {seconds} сек.\n"
                                f"Стоимость: {muse.token_price(seconds)} ток.\n"
                                "Выберите качество экспорта.",
                       reply_markup=_muse_resolution_keyboard(seconds))
        elif action == "muse_resolution" and resolution in muse.EXPORT_RESOLUTIONS:
            await _ask_for_muse_prompt(send, user_id, seconds, resolution)
        return True
    if data in {"magi2:duration:5", "magi2:duration:10", "magi2:duration:15"}:
        seconds = int(data.rsplit(":", 1)[1])
        await _ask_for_prompt(send, user_id, seconds, "1080p")
        return True
    repeat = re.fullmatch(r"magi2:(again|edit):([0-9a-f-]{32,36})", data)
    if repeat:
        draft = await _load_repeat(user_id, repeat[2])
        if not draft:
            await send(user_id, "Этот запуск уже недоступен для повтора.")
        elif repeat[1] == "edit":
            await send(user_id, _REPEAT_EDIT + repeat[2] + "\n"
                                "Ответьте новым промптом или приложите новый референс. "
                                "Если отправите только текст, исходный референс сохранится.",
                       reply_markup={"force_reply": True})
        elif callback.get("id"):
            nonce = uuid5(NAMESPACE_URL, f"nabex:magi:repeat:{user_id}:{callback['id']}").hex
            await _show_quote(user_id, nonce, draft, send)
        return True
    match = re.fullmatch(r"magi2:run:([0-9a-f]{32})", data)
    if match is None:
        return True
    nonce = match[1]
    redis = await get_redis()
    raw = await redis.get(_draft_key(user_id, nonce))
    if not raw:
        await send(user_id, "Время подтверждения истекло. Откройте /magi2 и создайте новый запрос.")
        return True
    draft = json.loads(raw)
    model = draft.get("model", magi.MODEL)
    is_muse = model == muse.MODEL
    label = muse.LABEL if is_muse else "MAGI‑2.5" if model == magi.MODEL_25 else "MAGI‑2"
    price = muse.token_price(draft["duration"]) if is_muse else magi.token_price(draft["duration"], model=model)
    if model == magi.MODEL_25:
        price = magi.magi25_price(draft["duration"], draft.get("reference_ms", 0))
    if price != draft["price"]:
        await send(user_id, "Цена изменилась. Откройте /magi2, чтобы получить новую стоимость.")
        return True
    fields = {
        "model": model, "mode": "text_to_video", "duration": str(draft["duration"]),
        "prompt": draft["prompt"], "resolution": draft["resolution"], "aspect_ratio": "9:16",
        "enable_audio": "1", "max_tokens": str(draft["price"]), "client_request_id": nonce,
    }
    file = None
    try:
        if draft.get("video_file_id") and model == magi.MODEL_25:
            file = await _video_file(draft["video_file_id"])
            fields.update(mode="omni_reference", reference_videos=file)
        elif draft["photo"]:
            photo = await download_photo(draft["photo"])
            if not 0 < len(photo) <= 10 * 1024 * 1024:
                raise HTTPException(422, "Стартовый кадр должен быть до 10 МБ.")
            file = UploadFile(io.BytesIO(photo), filename="start.jpg", headers=Headers({"content-type": "image/jpeg"}))
            fields.update(mode="image_to_video", start_frame=file)
        options = {} if is_muse else {"telegram_repeat_draft": draft}
        result = await workspace.submit(FormData(fields), user_id, telegram_chat_id=user_id, **options)
    except HTTPException as exc:
        await send(user_id, str(exc.detail))
        return True
    finally:
        if file:
            await file.close()
    if result.get("idempotent_replay"):
        await send(user_id, f"Этот запрос {label} уже принят.")
    else:
        await send(user_id, f"{label} принял заявку. Результат появится в этом чате.")
    return True
