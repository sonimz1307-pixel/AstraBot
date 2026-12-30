"""Private-chat entry, price confirmation and delivery for video dubbing."""

import asyncio
import json
import os
from uuid import UUID

import seed_audio_toapis as provider
import video_dubbing as jobs

PREFIX = "dub:"
LEGACY_MENU_LABEL = "Перевести видео"
MENU_LABEL = f"🌐 {LEGACY_MENU_LABEL}"


def _private_id(message, sender):
    chat = message.get("chat") or {}
    user_id = sender.get("id")
    return user_id if chat.get("type") == "private" and user_id and chat.get("id") == user_id else None


def _upload_prompt(language):
    return (
        f"Перевести видео · {provider.TARGET_LANGUAGES[language]}\n"
        "Ответьте на это сообщение видео MP4 или MOV до 20 МБ. Покажу цену перед запуском."
    )


async def handle_message(message, send, download):
    uid = _private_id(message, message.get("from") or {})
    if uid is None:
        return False
    text = str(message.get("text") or "").strip()
    data = (message.get("web_app_data") or {}).get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            data = None
    if (
        text in {"/translate_video", "/start translate_video"}
        or text.casefold() in {MENU_LABEL.casefold(), LEGACY_MENU_LABEL.casefold()}
        or isinstance(data, dict) and data.get("action") == "open_video_dubbing"
    ):
        if not jobs.enabled():
            await send(uid, "Перевод видео пока недоступен.")
        else:
            await send(uid, "На какой язык перевести видео?\n"
                            f"Тариф — 1 токен за каждые начатые {provider.SECONDS_PER_TOKEN} секунд.", reply_markup={"inline_keyboard": [
                [{"text": label, "callback_data": PREFIX + "lang:" + language}]
                for language, label in provider.TARGET_LANGUAGES.items()
            ]})
        return True

    reply = message.get("reply_to_message") or {}
    bot_id = os.getenv("TELEGRAM_BOT_TOKEN", "").partition(":")[0]
    if not bot_id or str((reply.get("from") or {}).get("id") or "") != bot_id:
        return False
    language = next((code for code in provider.TARGET_LANGUAGES if reply.get("text") == _upload_prompt(code)), None)
    if not language:
        return False
    if not jobs.enabled():
        await send(uid, "Перевод видео пока недоступен.")
        return True

    incoming = message.get("video") or message.get("document") or {}
    file_id = incoming.get("file_id")
    filename = incoming.get("file_name") or "video.mp4"
    if not file_id or incoming.get("file_size", 0) > provider.MAX_INPUT_BYTES:
        await send(uid, "Ответьте на запрос видео MP4 или MOV размером до 20 МБ.")
        return True
    try:
        raw = await download(file_id)
        row = await asyncio.to_thread(jobs.prepare, uid, raw, filename, incoming.get("mime_type") or "video/mp4", language, chat_id=uid)
    except ValueError as error:
        await send(uid, str(error))
    except Exception:
        await send(uid, "Не удалось прочитать видео. Попробуйте отправить файл ещё раз.")
    else:
        tokens = row["cost_tokens"]
        await send(uid, f"Длительность — {row['duration_sec']} сек. Стоимость — {tokens} ток.\n"
                        "После перевода пришлю MP4 и отдельный файл SRT.", reply_markup={"inline_keyboard": [[
            {"text": f"Перевести · {tokens} ток.", "callback_data": f"{PREFIX}run:{row['id']}:{tokens}"},
        ]]})
    return True


async def handle_callback(callback, send):
    uid = _private_id(callback.get("message") or {}, callback.get("from") or {})
    if uid is None:
        return
    if not jobs.enabled():
        await send(uid, "Перевод видео пока недоступен.")
        return
    fields = str(callback.get("data") or "").split(":")
    if len(fields) == 3 and fields[1] == "lang" and fields[2] in provider.TARGET_LANGUAGES:
        await send(uid, _upload_prompt(fields[2]), reply_markup={"force_reply": True, "selective": True})
    elif len(fields) == 4 and fields[1] == "run":
        try:
            row = await jobs.launch(uid, UUID(fields[2]), int(fields[3]))
        except (LookupError, ValueError) as error:
            await send(uid, str(error))
        except jobs.queue.ToAPIsPending:
            await send(uid, "Статус запуска уточняется. Можно повторить подтверждение.")
        else:
            if row["status"] == "failed":
                await send(uid, row["error_message"])
            elif row["status"] == "completed":
                await send(uid, "Дубляж уже готов. MP4 и SRT отправлены в этот чат.")
            else:
                await send(uid, "Перевожу видео. Пришлю сюда MP4 и отдельный SRT.")


async def deliver(row, send, send_video, send_document):
    uid, job_id = row["chat_id"], row["id"]
    if row["status"] == "failed" and not row["failure_sent"]:
        message = row["error_message"]
        if row.get("refunded_at"):
            message = f"Перевод не удался. Возвращено {row['cost_tokens']} ток."
        if not await send(uid, message):
            raise RuntimeError("Telegram did not confirm dubbing failure delivery")
        await asyncio.to_thread(jobs._update, job_id, {"failure_sent": True})
    if row["status"] != "completed":
        return
    if not row["video_sent"]:
        await send_video(uid, row["video_url"], "Перевод видео готов")
        await asyncio.to_thread(jobs._update, job_id, {"video_sent": True})
    if not row["subtitles_sent"]:
        if not await send_document(uid, row["subtitles_url"]):
            raise RuntimeError("Telegram did not confirm subtitle delivery")
        await asyncio.to_thread(jobs._update, job_id, {"subtitles_sent": True})
