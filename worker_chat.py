from __future__ import annotations

import asyncio
import base64
import json
import os
import time
import uuid
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import httpx

from ai_chat import openai_chat_answer
from kie_gpt_chat import KIE_GPT_MODEL, KIE_GPT_TITLE, kie_gpt_chat_answer, kie_gpt_image_url
from chat_file_text import extract_file_text
from chat_attachment_storage import (
    CHAT_ATTACHMENTS_BUCKET,
    create_signed_url,
    download_chat_attachment_bytes,
    upload_chat_attachment_bytes,
)
from chat_job_store import set_chat_job_status
from chat_memory_redis import (
    AI_CHAT_HISTORY_MAX,
    add_tg_chat_turn,
    get_tg_chat_memory,
    maybe_summarize_tg_chat_memory,
)
from kie_claude_chat import (
    KIE_CLAUDE_MODEL_ID,
    KIE_CLAUDE_FABLE_MODEL_ID,
    KIE_CLAUDE_FABLE_MAX_TOKENS,
    is_kie_claude_model,
    kie_claude_answer,
    kie_claude_display_name,
    kie_claude_history_messages_for_model,
    kie_claude_is_fable_model,
    kie_claude_max_tokens_for_model,
    kie_claude_summary_chars_for_model,
    normalize_kie_claude_model,
)
from queue_redis import (
    ack_reliable_job,
    dequeue_job,
    dequeue_reliable_job,
    enqueue_reliable_job,
    get_reliable_job_state,
    get_redis,
    requeue_reliable_job,
    set_reliable_job_state,
    touch_reliable_job,
)
from app.services.partner_program import apply_topup_event, bind_referral
from app.services.free_usage_events import log_free_usage_event_async
from app.services.workspace_storage_urls import workspace_storage_public_url
from billing_db import add_tokens, ledger_ref_exists
from db_supabase import supabase as sb

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TG_API = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}" if TELEGRAM_BOT_TOKEN else ""
TG_FILE = f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}" if TELEGRAM_BOT_TOKEN else ""

TG_CHAT_OPENAI_QUEUE_NAME = (os.getenv("TG_CHAT_OPENAI_QUEUE_NAME", "tg_chat_openai") or "tg_chat_openai").strip() or "tg_chat_openai"
TG_CHAT_CLAUDE_QUEUE_NAME = (os.getenv("TG_CHAT_CLAUDE_QUEUE_NAME", "tg_chat_claude") or "tg_chat_claude").strip() or "tg_chat_claude"
TG_CHAT_FABLE_QUEUE_NAME = (os.getenv("TG_CHAT_FABLE_QUEUE_NAME", "tg_chat_fable") or "tg_chat_fable").strip() or "tg_chat_fable"
WORKSPACE_CHAT_OPENAI_QUEUE_NAME = (os.getenv("WORKSPACE_CHAT_OPENAI_QUEUE_NAME", "workspace_chat_openai") or "workspace_chat_openai").strip() or "workspace_chat_openai"
WORKSPACE_CHAT_CLAUDE_QUEUE_NAME = (os.getenv("WORKSPACE_CHAT_CLAUDE_QUEUE_NAME", "workspace_chat_claude") or "workspace_chat_claude").strip() or "workspace_chat_claude"
WORKSPACE_CHAT_FABLE_QUEUE_NAME = (os.getenv("WORKSPACE_CHAT_FABLE_QUEUE_NAME", "workspace_chat_fable") or "workspace_chat_fable").strip() or "workspace_chat_fable"
PARTNER_EVENTS_QUEUE_NAME = (os.getenv("PARTNER_EVENTS_QUEUE_NAME", "partner_events") or "partner_events").strip() or "partner_events"
PARTNER_EVENTS_DEAD_LETTER_QUEUE_NAME = (
    os.getenv("PARTNER_EVENTS_DEAD_LETTER_QUEUE_NAME", f"{PARTNER_EVENTS_QUEUE_NAME}_dead_letter")
    or f"{PARTNER_EVENTS_QUEUE_NAME}_dead_letter"
).strip() or f"{PARTNER_EVENTS_QUEUE_NAME}_dead_letter"
PARTNER_EVENTS_RELIABLE_STALE_SEC = max(60, int(os.getenv("PARTNER_EVENTS_RELIABLE_STALE_SEC", "300") or "300"))
PARTNER_EVENTS_RELIABLE_TOUCH_SEC = max(5.0, float(os.getenv("PARTNER_EVENTS_RELIABLE_TOUCH_SEC", "30") or "30"))
PARTNER_EVENTS_MAX_ATTEMPTS = max(1, int(os.getenv("PARTNER_EVENTS_MAX_ATTEMPTS", "5") or "5"))
PARTNER_EVENTS_RETRY_BASE_SEC = max(0.5, float(os.getenv("PARTNER_EVENTS_RETRY_BASE_SEC", "2") or "2"))
PARTNER_EVENTS_RETRY_MAX_SEC = max(
    PARTNER_EVENTS_RETRY_BASE_SEC,
    float(os.getenv("PARTNER_EVENTS_RETRY_MAX_SEC", "30") or "30"),
)
TG_CHAT_RELIABLE_STALE_SEC = max(60, int(os.getenv("TG_CHAT_RELIABLE_STALE_SEC", "300") or "300"))
TG_CHAT_RELIABLE_TOUCH_SEC = max(5.0, float(os.getenv("TG_CHAT_RELIABLE_TOUCH_SEC", "30") or "30"))
TG_CHAT_JOB_STATE_TTL_SEC = max(3600, int(os.getenv("TG_CHAT_JOB_STATE_TTL_SEC", str(7 * 24 * 3600)) or str(7 * 24 * 3600)))
TG_CHAT_JOB_STATE_PREFIX = (os.getenv("TG_CHAT_JOB_STATE_PREFIX", "astrabot:tgchat:job") or "astrabot:tgchat:job").strip().rstrip(":")
TG_BROADCAST_QUEUE_NAME = (os.getenv("TG_BROADCAST_QUEUE_NAME", "tg_broadcast") or "tg_broadcast").strip() or "tg_broadcast"
ADMIN_IDS = set(
    int(x)
    for x in (os.getenv("ADMIN_IDS", "") or "").replace(";", ",").split(",")
    if x.strip().isdigit()
)

TG_CHAT_OPENAI_CONCURRENCY = int(os.getenv("TG_CHAT_OPENAI_CONCURRENCY", "3") or "3")
TG_CHAT_CLAUDE_CONCURRENCY = int(os.getenv("TG_CHAT_CLAUDE_CONCURRENCY", "2") or "2")
TG_CHAT_FABLE_CONCURRENCY = int(os.getenv("TG_CHAT_FABLE_CONCURRENCY", "3") or "3")
WORKSPACE_CHAT_OPENAI_CONCURRENCY = int(os.getenv("WORKSPACE_CHAT_OPENAI_CONCURRENCY", "3") or "3")
WORKSPACE_CHAT_CLAUDE_CONCURRENCY = int(os.getenv("WORKSPACE_CHAT_CLAUDE_CONCURRENCY", "2") or "2")
WORKSPACE_CHAT_FABLE_CONCURRENCY = int(os.getenv("WORKSPACE_CHAT_FABLE_CONCURRENCY", "3") or "3")
TG_BROADCAST_CONCURRENCY = int(os.getenv("TG_BROADCAST_CONCURRENCY", "1") or "1")
TG_BROADCAST_BATCH_SIZE = int(os.getenv("TG_BROADCAST_BATCH_SIZE", "1000") or "1000")
TG_BROADCAST_DELAY_SEC = float(os.getenv("TG_BROADCAST_DELAY_SEC", "0.05") or "0.05")
TG_BROADCAST_PROGRESS_EVERY = int(os.getenv("TG_BROADCAST_PROGRESS_EVERY", "500") or "500")

AI_CHAT_FILE_MAX_BYTES = int(os.getenv("AI_CHAT_FILE_MAX_BYTES", str(10 * 1024 * 1024)) or str(10 * 1024 * 1024))
AI_CHAT_FILE_TEXT_MAX_CHARS = int(os.getenv("AI_CHAT_FILE_TEXT_MAX_CHARS", "50000") or "50000")
CHAT_USER_LOCK_TTL_SEC = max(1, int(os.getenv("CHAT_USER_LOCK_TTL_SEC", "180") or "180"))
CHAT_USER_LOCK_WAIT_SEC = float(os.getenv("CHAT_USER_LOCK_WAIT_SEC", "1.0") or "1.0")
CHAT_USER_LOCK_MAX_WAIT_SEC = float(os.getenv("CHAT_USER_LOCK_MAX_WAIT_SEC", "240") or "240")
CHAT_USER_LOCK_HEARTBEAT_SEC = max(0.25, min(30.0, CHAT_USER_LOCK_TTL_SEC / 3.0))

TG_LONG_ANSWER_FILE_THRESHOLD = int(os.getenv("TG_LONG_ANSWER_FILE_THRESHOLD", "3500") or "3500")
TG_LONG_ANSWER_PREVIEW_CHARS = int(os.getenv("TG_LONG_ANSWER_PREVIEW_CHARS", "400") or "400")
TG_LONG_ANSWER_SIGNED_TTL_SEC = int(os.getenv("TG_LONG_ANSWER_SIGNED_TTL_SEC", str(7 * 24 * 3600)) or str(7 * 24 * 3600))

DEFAULT_TG_SYSTEM_PROMPT = (
    "Ты Claude Sonnet 5 внутри AstraBot. Отвечай на русском, кратко и по делу. "
    "Рассуждение включено, но не раскрывай внутренние рассуждения — сразу давай готовый ответ. "
    "Интернет выключен. Если нужны актуальные данные, честно скажи, что без интернета их нельзя проверить. "
    "Файлы анализируй только по тексту, который передал backend. Не используй LaTeX/TeX."
)

sem_tg_openai = asyncio.Semaphore(max(1, TG_CHAT_OPENAI_CONCURRENCY))
sem_tg_claude = asyncio.Semaphore(max(1, TG_CHAT_CLAUDE_CONCURRENCY))
sem_tg_fable = asyncio.Semaphore(max(1, TG_CHAT_FABLE_CONCURRENCY))
sem_workspace_openai = asyncio.Semaphore(max(1, WORKSPACE_CHAT_OPENAI_CONCURRENCY))
sem_workspace_claude = asyncio.Semaphore(max(1, WORKSPACE_CHAT_CLAUDE_CONCURRENCY))
sem_workspace_fable = asyncio.Semaphore(max(1, WORKSPACE_CHAT_FABLE_CONCURRENCY))
sem_tg_broadcast = asyncio.Semaphore(max(1, TG_BROADCAST_CONCURRENCY))


def _job_kind(job: Dict[str, Any]) -> str:
    return str(job.get("kind") or "").strip().lower()


def _job_model_key(job: Dict[str, Any]) -> str:
    model_key = str(job.get("model_key") or "").strip().lower()
    model_id = str(job.get("model") or job.get("model_actual") or "").lower()
    if model_key in {"openai", "chatgpt", "gpt"} or (not model_key and model_id.startswith("gpt-")):
        return "openai"
    if model_key in {"fable", "claude_fable", "claude-fable", "claude-fable-5"}:
        return "claude_fable"
    model_actual = normalize_kie_claude_model(job.get("model") or job.get("model_actual") or "")
    if kie_claude_is_fable_model(model_actual):
        return "claude_fable"
    return "claude"


def _sem_for_job(job: Dict[str, Any]) -> asyncio.Semaphore:
    kind = _job_kind(job)
    model_key = _job_model_key(job)
    if kind == "tg_broadcast":
        return sem_tg_broadcast
    if kind == "tg_ai_chat":
        if model_key == "openai":
            return sem_tg_openai
        if model_key == "claude_fable":
            return sem_tg_fable
        return sem_tg_claude
    if model_key == "openai":
        return sem_workspace_openai
    if model_key == "claude_fable":
        return sem_workspace_fable
    return sem_workspace_claude


async def tg_send_chat_action(chat_id: int, action: str = "typing") -> None:
    if not TG_API:
        return
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            await client.post(f"{TG_API}/sendChatAction", json={"chat_id": int(chat_id), "action": action})
    except Exception:
        pass


async def tg_send_message(chat_id: int, text: str, reply_markup: Optional[dict] = None) -> Optional[int]:
    if not TG_API:
        print("[chat_worker] TELEGRAM_BOT_TOKEN is not set", flush=True)
        return None
    payload: Dict[str, Any] = {"chat_id": int(chat_id), "text": text}
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(f"{TG_API}/sendMessage", json=payload)
    try:
        data = response.json()
        if isinstance(data, dict) and data.get("ok"):
            return int((data.get("result") or {}).get("message_id") or 0) or None
    except Exception:
        pass
    return None


async def tg_edit_message_text(
    chat_id: int,
    message_id: Optional[int],
    text: str,
    reply_markup: Optional[dict] = None,
) -> Optional[bool]:
    """Edit the existing 'thinking' message; True=done, False=permanent edit rejection, None=uncertain."""
    if not TG_API or not message_id:
        return None
    payload: Dict[str, Any] = {
        "chat_id": int(chat_id),
        "message_id": int(message_id),
        "text": str(text or "")[:4096],
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(f"{TG_API}/editMessageText", json=payload)
        data = response.json() if response.content else {}
        if isinstance(data, dict) and data.get("ok"):
            return True
        description = str((data or {}).get("description") or "").lower() if isinstance(data, dict) else ""
        if "message is not modified" in description:
            return True
        if any(marker in description for marker in ("message to edit not found", "message can't be edited", "message identifier is not specified")):
            return False
        print(f"[chat_worker] Telegram editMessageText failed chat_id={chat_id}: {description[:240]}", flush=True)
        return None
    except Exception as exc:
        print(f"[chat_worker] Telegram editMessageText request failed chat_id={chat_id}: {type(exc).__name__}", flush=True)
        return None


async def tg_delete_message(chat_id: int, message_id: Optional[int]) -> None:
    if not TG_API or not message_id:
        return
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            await client.post(f"{TG_API}/deleteMessage", json={"chat_id": int(chat_id), "message_id": int(message_id)})
    except Exception:
        pass


async def tg_send_document_bytes(
    chat_id: int,
    raw: bytes,
    *,
    filename: str,
    caption: Optional[str] = None,
    reply_markup: Optional[dict] = None,
) -> bool:
    if not TG_API:
        print("[chat_worker] TELEGRAM_BOT_TOKEN is not set", flush=True)
        return False
    data: Dict[str, Any] = {"chat_id": str(int(chat_id))}
    if caption:
        data["caption"] = str(caption)[:1024]
    if reply_markup is not None:
        data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    files = {"document": (filename, raw, "text/plain; charset=utf-8")}
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(f"{TG_API}/sendDocument", data=data, files=files)
        payload = response.json() if response.content else {}
        return bool(isinstance(payload, dict) and payload.get("ok"))
    except Exception as exc:
        print(f"[chat_worker] sendDocument failed: {exc}", flush=True)
        return False


async def _upload_long_answer_text(
    text: str,
    *,
    chat_id: int,
    user_id: int = 0,
    job_id: str = "",
) -> str:
    raw = (text or "").encode("utf-8")
    if not raw:
        return ""
    filename = f"astrabot_answer_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.txt"
    try:
        storage_ref = await upload_chat_attachment_bytes(
            raw,
            filename=filename,
            content_type="text/plain; charset=utf-8",
            user_id=user_id or chat_id,
            origin="telegram-long-answer",
            job_id=job_id or None,
        )
        bucket = str(storage_ref.get("storage_bucket") or CHAT_ATTACHMENTS_BUCKET)
        path = str(storage_ref.get("storage_path") or "")
        signed = await create_signed_url(bucket, path, expires_in=TG_LONG_ANSWER_SIGNED_TTL_SEC) if path else ""
        return signed or str(storage_ref.get("storage_url") or "")
    except Exception as exc:
        print(f"[chat_worker] long answer upload failed job={job_id}: {exc}", flush=True)
        return ""


async def tg_send_long_message(
    chat_id: int,
    text: str,
    reply_markup: Optional[dict] = None,
    *,
    user_id: int = 0,
    job_id: str = "",
) -> None:
    clean = str(text or "").strip() or "Пустой ответ от модели."

    if len(clean) >= max(1, TG_LONG_ANSWER_FILE_THRESHOLD):
        raw = clean.encode("utf-8")
        # Keep the chat compact: by default show only ~400 chars, not a huge preview block.
        preview_limit = max(120, min(TG_LONG_ANSWER_PREVIEW_CHARS, 900))
        preview = clean[:preview_limit].strip()
        if len(clean) > preview_limit:
            preview += "…"

        download_url = await _upload_long_answer_text(clean, chat_id=chat_id, user_id=user_id, job_id=job_id)
        filename = f"astrabot_answer_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.txt"
        sent_file = await tg_send_document_bytes(
            chat_id,
            raw,
            filename=filename,
            caption="Полный ответ AstraBot в TXT",
        )
        if sent_file or download_url:
            notice = "📄 Ответ получился длинным.\n"
            if sent_file:
                notice += "Полный текст прикрепил TXT-файлом.\n"
            elif download_url:
                notice += "Полный текст доступен по кнопке ниже.\n"
            notice += f"\nКраткое начало:\n\n{preview}"

            effective_reply_markup = reply_markup
            if download_url:
                download_button = {"text": "🔗 Скачать TXT", "url": download_url}
                if isinstance(reply_markup, dict) and isinstance(reply_markup.get("inline_keyboard"), list):
                    effective_reply_markup = {
                        **reply_markup,
                        "inline_keyboard": [[download_button], *reply_markup.get("inline_keyboard", [])],
                    }
                else:
                    effective_reply_markup = {"inline_keyboard": [[download_button]]}

            await tg_send_message(chat_id, notice[:3900], reply_markup=effective_reply_markup)
            return

        # If both Storage and Telegram document delivery fail, fall back to safe chunking without a misleading file notice.

    chunks: List[str] = []
    while len(clean) > 3900:
        cut = clean.rfind("\n", 0, 3900)
        if cut < 1000:
            cut = 3900
        chunks.append(clean[:cut].strip())
        clean = clean[cut:].strip()
    chunks.append(clean)
    for index, chunk in enumerate(chunks):
        await tg_send_message(chat_id, chunk, reply_markup=reply_markup if index == len(chunks) - 1 else None)


async def tg_get_file_path(file_id: str) -> str:
    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(f"{TG_API}/getFile", params={"file_id": file_id})
    response.raise_for_status()
    data = response.json()
    return str((data.get("result") or {}).get("file_path") or "")


async def tg_download_file_bytes(file_path: str) -> bytes:
    async with httpx.AsyncClient(timeout=120.0) as client:
        response = await client.get(f"{TG_FILE}/{file_path}")
    response.raise_for_status()
    return response.content


async def _typing_heartbeat(chat_id: int, stop: asyncio.Event) -> None:
    while not stop.is_set():
        await tg_send_chat_action(chat_id, "typing")
        try:
            await asyncio.wait_for(stop.wait(), timeout=4.0)
        except asyncio.TimeoutError:
            continue


async def _redis_lock_heartbeat(
    r: Any,
    key: str,
    token: str,
    stop: asyncio.Event,
    lost: asyncio.Event,
) -> None:
    """Extend a chat lock only while this worker still owns its Redis key."""
    refresh_script = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
    return 1
end
return 0
"""
    ttl = max(1, int(CHAT_USER_LOCK_TTL_SEC))
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=CHAT_USER_LOCK_HEARTBEAT_SEC)
            return
        except asyncio.TimeoutError:
            pass
        try:
            owned = bool(int(await r.eval(refresh_script, 1, key, token, ttl) or 0))
        except Exception as exc:
            # Retry transient Redis errors; a later compare-and-refresh detects lost ownership.
            print(f"[chat_worker] Redis chat lock refresh failed: {type(exc).__name__}", flush=True)
            continue
        if not owned:
            lost.set()
            print("[chat_worker] Redis chat lock ownership lost; protected writes will stop.", flush=True)
            return


@dataclass(frozen=True)
class _ChatLockLease:
    redis: Any
    key: str
    token: str
    lost: asyncio.Event


@asynccontextmanager
async def _redis_lock(lock_name: str):
    r = await get_redis()
    token = str(uuid.uuid4())
    key = f"astrabot:lock:{lock_name}"
    ttl = max(1, int(CHAT_USER_LOCK_TTL_SEC))
    start = time.time()
    acquired = False
    while time.time() - start < CHAT_USER_LOCK_MAX_WAIT_SEC:
        acquired = bool(await r.set(key, token, nx=True, ex=ttl))
        if acquired:
            break
        await asyncio.sleep(CHAT_USER_LOCK_WAIT_SEC)
    if not acquired:
        raise TimeoutError(f"Не удалось получить lock для {lock_name}")

    stop = asyncio.Event()
    lost = asyncio.Event()
    heartbeat = asyncio.create_task(_redis_lock_heartbeat(r, key, token, stop, lost))
    release_script = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""
    try:
        yield _ChatLockLease(redis=r, key=key, token=token, lost=lost)
        _assert_chat_lock_owned(_ChatLockLease(redis=r, key=key, token=token, lost=lost))
    finally:
        stop.set()
        if not heartbeat.done():
            heartbeat.cancel()
        try:
            await heartbeat
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            print(f"[chat_worker] Redis chat lock heartbeat stopped: {type(exc).__name__}", flush=True)
        try:
            # Atomic compare-and-delete prevents an expired owner's cleanup from deleting a new lock.
            await r.eval(release_script, 1, key, token)
        except Exception as exc:
            print(f"[chat_worker] Redis chat lock release failed: {type(exc).__name__}", flush=True)


def _assert_chat_lock_owned(lease: _ChatLockLease) -> None:
    if lease.lost.is_set():
        raise RuntimeError("Обработка диалога прервана. Повтори сообщение, пожалуйста.")


def _tg_chat_job_state_key(job_id: str) -> str:
    clean = str(job_id or "").strip()
    if not clean:
        raise ValueError("Telegram chat job_id is required")
    return f"{TG_CHAT_JOB_STATE_PREFIX}:{clean}"


async def _get_tg_chat_job_state(lease: _ChatLockLease, job_id: str) -> Dict[str, Any]:
    raw = await lease.redis.get(_tg_chat_job_state_key(job_id))
    if not raw:
        return {}
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    try:
        state = json.loads(raw)
    except Exception as exc:
        raise RuntimeError("Telegram chat job state is unreadable") from exc
    if not isinstance(state, dict):
        raise RuntimeError("Telegram chat job state has an invalid shape")
    return state


async def _write_tg_chat_job_state(
    lease: _ChatLockLease,
    job_id: str,
    state: Dict[str, Any],
) -> None:
    key = _tg_chat_job_state_key(job_id)
    payload = dict(state or {})
    payload["updated_at"] = time.time()
    script = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
    return 0
end
redis.call('SET', KEYS[2], ARGV[2], 'EX', tonumber(ARGV[3]))
return 1
"""
    changed = int(await lease.redis.eval(
        script, 2, lease.key, key, lease.token,
        json.dumps(payload, ensure_ascii=False), TG_CHAT_JOB_STATE_TTL_SEC,
    ) or 0)
    if not changed:
        raise RuntimeError("Telegram chat job state write rejected: lock ownership lost")


async def _claim_tg_chat_provider_submission(lease: _ChatLockLease, job_id: str) -> bool:
    key = _tg_chat_job_state_key(job_id)
    payload = json.dumps({"phase": "submitting", "updated_at": time.time()}, ensure_ascii=False)
    script = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
    return -1
end
if redis.call('EXISTS', KEYS[2]) == 1 then
    return 0
end
redis.call('SET', KEYS[2], ARGV[2], 'EX', tonumber(ARGV[3]))
return 1
"""
    result = int(await lease.redis.eval(
        script, 2, lease.key, key, lease.token, payload, TG_CHAT_JOB_STATE_TTL_SEC,
    ) or 0)
    if result < 0:
        raise RuntimeError("Telegram chat provider fence rejected: lock ownership lost")
    return result == 1


async def _save_tg_chat_answer(
    lease: _ChatLockLease,
    job_id: str,
    *,
    answer: str,
    memory_user: str,
    model_actual: str,
) -> Dict[str, Any]:
    key = _tg_chat_job_state_key(job_id)
    state = {
        "phase": "answer_saved",
        "answer": str(answer or ""),
        "memory_user": str(memory_user or ""),
        "model_actual": str(model_actual or ""),
        "delivery_started": False,
        "updated_at": time.time(),
    }
    payload = json.dumps(state, ensure_ascii=False)
    script = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
    return -1
end
local raw = redis.call('GET', KEYS[2])
if not raw then
    return 0
end
local ok, current = pcall(cjson.decode, raw)
if not ok then
    return -2
end
if current.phase == 'submitting' then
    redis.call('SET', KEYS[2], ARGV[2], 'EX', tonumber(ARGV[4]))
    return 1
end
if current.phase == 'answer_saved' and current.answer == ARGV[3] then
    return 1
end
return 0
"""
    result = int(await lease.redis.eval(
        script, 2, lease.key, key, lease.token, payload,
        str(answer or ""), TG_CHAT_JOB_STATE_TTL_SEC,
    ) or 0)
    if result != 1:
        raise RuntimeError("Telegram chat answer could not be persisted safely")
    return state




def _job_charge_tokens(job: Dict[str, Any]) -> int:
    try:
        return max(0, int(job.get("charge_tokens") or 0))
    except Exception:
        return 0


def _job_charge_ref_id(job: Dict[str, Any]) -> str:
    return str(job.get("charge_ref_id") or "").strip()


async def _refund_paid_chat_job(job: Dict[str, Any], *, stage: str, error: str = "") -> bool:
    charge_tokens = _job_charge_tokens(job)
    charge_ref_id = _job_charge_ref_id(job)
    if charge_tokens <= 0 or not charge_ref_id:
        return True
    try:
        user_id_raw = str(job.get("user_id") or "").strip()
        user_id = int(user_id_raw) if user_id_raw.isdigit() else int(job.get("telegram_user_id") or 0)
        if user_id <= 0:
            return True
        reason = str(job.get("refund_reason") or "claude_fable_chat_refund").strip() or "claude_fable_chat_refund"
        already_refunded = await asyncio.to_thread(
            ledger_ref_exists, reason=reason, ref_id=charge_ref_id,
        )
        if already_refunded:
            return True
        await asyncio.to_thread(
            lambda: add_tokens(
                user_id,
                charge_tokens,
                reason=reason,
                ref_id=charge_ref_id,
                meta={
                    "stage": stage,
                    "error": str(error or "")[:500],
                    "job_id": str(job.get("job_id") or ""),
                    "model": str(job.get("model") or job.get("model_actual") or KIE_CLAUDE_FABLE_MODEL_ID),
                },
            )
        )
        return True
    except Exception as exc:
        print(f"[chat_worker] paid chat refund failed job={job.get('job_id')}: {exc}", flush=True)
        return False

async def _prepare_tg_file_context(job: Dict[str, Any], incoming_text: str) -> tuple[str, str, List[bytes], str]:
    file_meta = job.get("file") if isinstance(job.get("file"), dict) else None
    if not file_meta:
        return incoming_text, incoming_text, [], ""

    user_id = int(job.get("user_id") or 0)
    filename = str(file_meta.get("filename") or "file").strip() or "file"
    file_id = str(file_meta.get("file_id") or "").strip()
    mime_type = str(file_meta.get("mime_type") or "application/octet-stream").strip()
    size_bytes = int(file_meta.get("size_bytes") or 0)
    if not file_id:
        raise RuntimeError("Не смог прочитать file_id файла. Отправь файл ещё раз.")
    if size_bytes > AI_CHAT_FILE_MAX_BYTES:
        raise RuntimeError("Файл больше 10 МБ. Для Claude/ChatGPT можно отправлять файлы до 10 МБ.")

    file_path = await tg_get_file_path(file_id)
    raw = await tg_download_file_bytes(file_path)
    storage_ref: Dict[str, Any] = {}
    try:
        storage_ref = await upload_chat_attachment_bytes(
            raw,
            filename=filename,
            content_type=mime_type,
            user_id=user_id,
            origin="telegram",
            job_id=str(job.get("job_id") or "") or None,
        )
    except Exception as exc:
        # Storage must not break the chat answer; Redis still only contains Telegram file_id.
        print(f"[chat_worker] tg attachment storage upload failed job={job.get('job_id')}: {exc}", flush=True)

    is_image = str(file_meta.get("kind") or "").strip().lower() == "image" or mime_type.lower().startswith("image/")
    if is_image:
        user_text = incoming_text or "Опиши изображение и ответь по нему кратко и полезно."
        file_context = f"Пользователь приложил изображение: {filename} · {max(1, round(len(raw) / 1024))} KB"
        if storage_ref.get("storage_path"):
            file_context += f"\nStorage: {storage_ref.get('storage_bucket')}/{storage_ref.get('storage_path')}"
        memory_user = user_text + f"\n🖼 Изображение: {filename} ({max(1, round(len(raw) / 1024))} KB)"
        return f"{user_text}\n\n{file_context}", memory_user, [raw], str(storage_ref.get("storage_url") or "")

    kind, extracted, notice = extract_file_text(raw, filename, mime_type)
    extracted = (extracted or "")[:AI_CHAT_FILE_TEXT_MAX_CHARS]

    user_text = incoming_text or "Проанализируй приложенный файл и дай краткий полезный вывод."
    file_context = f"Пользователь приложил файл: {filename} · {kind} · {max(1, round(len(raw) / 1024))} KB"
    if storage_ref.get("storage_path"):
        file_context += f"\nStorage: {storage_ref.get('storage_bucket')}/{storage_ref.get('storage_path')}"
    if notice:
        file_context += f"\nЗаметка: {notice}"
    if extracted:
        file_context += f"\n\nИзвлечённый текст файла, первые {min(len(extracted), AI_CHAT_FILE_TEXT_MAX_CHARS)} символов:\n{extracted}"
    else:
        file_context += "\n\nТекст из файла извлечь не удалось. Ответь пользователю честно и попроси прислать текстовый/PDF/DOCX файл, если нужен анализ содержимого."

    memory_user = user_text + f"\n📎 Файл: {filename} ({kind}, {max(1, round(len(raw) / 1024))} KB)"
    return f"{user_text}\n\n{file_context}", memory_user, [], ""


async def _deliver_tg_chat_text(
    lease: _ChatLockLease,
    job: Dict[str, Any],
    state: Dict[str, Any],
    text: str,
    reply_markup: Optional[dict],
) -> bool:
    chat_id = int(job.get("chat_id") or 0)
    status_message_id = int(job.get("status_message_id") or 0) or None
    if status_message_id:
        # Editing the existing progress message is safe to repeat after an uncertain HTTP response.
        edited = await tg_edit_message_text(chat_id, status_message_id, text, reply_markup=reply_markup)
        if edited is True:
            return True
        if edited is None:
            return False
        # A permanent edit rejection (for example, a deleted/old placeholder) falls back to one send.

    # Without a reusable message_id, send at most once: Telegram sendMessage has no idempotency key.
    if state.get("delivery_started"):
        return True
    state["delivery_started"] = True
    await _write_tg_chat_job_state(lease, str(job.get("job_id") or ""), state)
    try:
        message_id = await tg_send_message(chat_id, text, reply_markup=reply_markup)
    except Exception as exc:
        print(f"[chat_worker] Telegram chat delivery outcome unknown job={job.get('job_id')}: {type(exc).__name__}", flush=True)
        message_id = None
    if message_id:
        state["delivered_message_id"] = int(message_id)
    else:
        state["delivery_unknown"] = True
    await _write_tg_chat_job_state(lease, str(job.get("job_id") or ""), state)
    return True


async def _deliver_tg_chat_answer(
    lease: _ChatLockLease,
    job: Dict[str, Any],
    state: Dict[str, Any],
    answer: str,
) -> bool:
    clean = str(answer or "").strip() or "Пустой ответ от модели."
    reply_markup = job.get("reply_markup") if isinstance(job.get("reply_markup"), dict) else None
    if len(clean) < max(1, TG_LONG_ANSWER_FILE_THRESHOLD):
        return await _deliver_tg_chat_text(lease, job, state, clean, reply_markup)

    preview_limit = max(120, min(TG_LONG_ANSWER_PREVIEW_CHARS, 900))
    preview = clean[:preview_limit].strip()
    if len(clean) > preview_limit:
        preview += "…"
    download_url = await _upload_long_answer_text(
        clean,
        chat_id=int(job.get("chat_id") or 0),
        user_id=int(job.get("user_id") or 0),
        job_id=str(job.get("job_id") or ""),
    )

    # Preserve the existing TXT attachment UX, but fence it before sendDocument because Telegram has no idempotency key.
    sent_file = bool(state.get("document_delivered"))
    if not state.get("document_delivery_started"):
        state["document_delivery_started"] = True
        await _write_tg_chat_job_state(lease, str(job.get("job_id") or ""), state)
        filename = f"astrabot_answer_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.txt"
        sent_file = await tg_send_document_bytes(
            int(job.get("chat_id") or 0),
            clean.encode("utf-8"),
            filename=filename,
            caption="Полный ответ AstraBot в TXT",
        )
        state["document_delivered"] = bool(sent_file)
        state["document_delivery_unknown"] = not bool(sent_file)
        await _write_tg_chat_job_state(lease, str(job.get("job_id") or ""), state)

    notice = "📄 Ответ получился длинным.\n"
    if sent_file:
        notice += "Полный текст прикрепил TXT-файлом.\n"
    elif download_url:
        notice += "Полный текст доступен по кнопке ниже.\n"
    else:
        notice += "Отправку полного TXT-файла не удалось подтвердить; повторно не отправляю, чтобы не создавать дубликаты. Попроси меня продолжить.\n"
    notice += f"\nКраткое начало:\n\n{preview}"

    effective_markup = reply_markup
    if download_url:
        download_button = {"text": "🔗 Скачать TXT", "url": download_url}
        if isinstance(reply_markup, dict) and isinstance(reply_markup.get("inline_keyboard"), list):
            effective_markup = {
                **reply_markup,
                "inline_keyboard": [[download_button], *reply_markup.get("inline_keyboard", [])],
            }
        else:
            effective_markup = {"inline_keyboard": [[download_button]]}
    return await _deliver_tg_chat_text(lease, job, state, notice[:3900], effective_markup)


async def _resume_tg_chat_failed_job(
    lease: _ChatLockLease,
    job: Dict[str, Any],
    state: Dict[str, Any],
) -> bool:
    if state.get("refund_pending", False):
        refunded = await _refund_paid_chat_job(
            job,
            stage=str(state.get("stage") or "tg_worker_exception"),
            error=str(state.get("error") or ""),
        )
        if not refunded:
            raise RuntimeError("Paid Telegram chat refund is not yet confirmed")
        state["refund_pending"] = False
        await _write_tg_chat_job_state(lease, str(job.get("job_id") or ""), state)

    if state.get("notified"):
        return True
    message = str(state.get("error") or "Чат временно не ответил. Попробуй отправить запрос ещё раз.")
    delivered = await _deliver_tg_chat_text(
        lease,
        job,
        state,
        message[:3900],
        job.get("reply_markup") if isinstance(job.get("reply_markup"), dict) else None,
    )
    if delivered:
        state["notified"] = True
        await _write_tg_chat_job_state(lease, str(job.get("job_id") or ""), state)
    return delivered


async def _settle_tg_chat_failure(
    lease: _ChatLockLease,
    job: Dict[str, Any],
    *,
    stage: str,
    error: str,
) -> bool:
    error_text = str(error or "неизвестная ошибка")[:700]
    if not error_text.startswith(("❌", "⚠️")):
        error_text = f"❌ Чат временно не ответил: {error_text}"
    state = {
        "phase": "failed",
        "stage": str(stage or "tg_worker_exception"),
        "error": error_text,
        "refund_pending": True,
        "notified": False,
        "delivery_started": False,
        "updated_at": time.time(),
    }
    # Persist the terminal decision before refunding. A replay resumes settlement instead of calling KIE again.
    await _write_tg_chat_job_state(lease, str(job.get("job_id") or ""), state)
    return await _resume_tg_chat_failed_job(lease, job, state)


async def process_tg_ai_chat_job(job: Dict[str, Any]) -> bool:
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    incoming_text = str(job.get("text") or "").strip()
    model_key = _job_model_key(job)
    job_id = str(job.get("job_id") or "").strip()
    default_prompt = f"Ты {KIE_GPT_TITLE}, помощник в Telegram." if model_key == "openai" else DEFAULT_TG_SYSTEM_PROMPT
    system_prompt = str(job.get("system_prompt") or "").strip() or default_prompt

    if not chat_id or not user_id or not job_id:
        print(f"[chat_worker] bad tg job={job.get('job_id')}: missing chat_id/user_id/job_id", flush=True)
        return True

    stop = asyncio.Event()
    typing_task = asyncio.create_task(_typing_heartbeat(chat_id, stop))
    try:
        async with _redis_lock(f"tgchat:{chat_id}:{user_id}") as lease:
            state = await _get_tg_chat_job_state(lease, job_id)
            phase = str(state.get("phase") or "").strip().lower()

            if phase == "completed":
                return True
            if phase == "failed":
                return await _resume_tg_chat_failed_job(lease, job, state)
            if phase == "submitting":
                return await _settle_tg_chat_failure(
                    lease,
                    job,
                    stage="submission_outcome_unknown",
                    error=(
                        "⚠️ Не удалось подтвердить результат запроса к модели. "
                        "Чтобы не запускать повторный платный запрос, я не буду повторять его автоматически. "
                        "Если списывались токены Claude Fable, они возвращаются. Отправь новый запрос, если хочешь повторить."
                    ),
                )
            if phase == "answer_saved":
                answer = str(state.get("answer") or "")
                memory_user = str(state.get("memory_user") or incoming_text)
                model_actual = str(state.get("model_actual") or job.get("model") or "")
            elif phase:
                return await _settle_tg_chat_failure(
                    lease,
                    job,
                    stage="unknown_job_state",
                    error="⚠️ Состояние запроса не удалось безопасно восстановить. Повторный вызов модели отключён.",
                )
            else:
                try:
                    user_payload, memory_user, image_bytes_list, storage_url = await _prepare_tg_file_context(job, incoming_text)
                except Exception as exc:
                    return await _settle_tg_chat_failure(
                        lease, job, stage="tg_file_preflight_failed", error=str(exc),
                    )

                model_actual = str(job.get("model") or "").strip()
                memory: Optional[Dict[str, Any]] = None
                if model_key == "openai":
                    # Reading existing memory is local Redis work; no provider request is made here.
                    memory = await get_tg_chat_memory(chat_id, user_id)

                claimed = await _claim_tg_chat_provider_submission(lease, job_id)
                if not claimed:
                    state = await _get_tg_chat_job_state(lease, job_id)
                    phase = str(state.get("phase") or "").strip().lower()
                    if phase == "answer_saved":
                        answer = str(state.get("answer") or "")
                        memory_user = str(state.get("memory_user") or incoming_text)
                        model_actual = str(state.get("model_actual") or job.get("model") or "")
                    elif phase == "completed":
                        return True
                    elif phase == "failed":
                        return await _resume_tg_chat_failed_job(lease, job, state)
                    else:
                        return await _settle_tg_chat_failure(
                            lease,
                            job,
                            stage="submission_outcome_unknown",
                            error=(
                                "⚠️ Не удалось подтвердить результат запроса к модели. "
                                "Повторный вызов отключён, чтобы избежать двойной генерации."
                            ),
                        )
                else:
                    try:
                        if model_key == "openai":
                            assert memory is not None
                        else:
                            # This helper may call KIE to summarize old dialogue, so it runs only after the submission fence.
                            _assert_chat_lock_owned(lease)
                            memory = await maybe_summarize_tg_chat_memory(
                                chat_id,
                                user_id,
                                lock_key=lease.key,
                                lock_token=lease.token,
                            )
                        history = (memory.get("hist") or [])[-AI_CHAT_HISTORY_MAX:]
                        summary = str(memory.get("summary") or "")

                        if model_key == "openai":
                            model_actual = KIE_GPT_MODEL
                            image_urls = [await kie_gpt_image_url(raw, storage_url) for raw in image_bytes_list]
                            _assert_chat_lock_owned(lease)
                            answer = await kie_gpt_chat_answer(
                                user_text=user_payload,
                                system_prompt=system_prompt,
                                history=history,
                                max_tokens=1500,
                                image_urls=image_urls,
                            )
                        else:
                            model_actual = normalize_kie_claude_model(model_actual) or KIE_CLAUDE_MODEL_ID
                            history_limit = kie_claude_history_messages_for_model(model_actual)
                            summary_limit = kie_claude_summary_chars_for_model(model_actual)
                            max_tokens = kie_claude_max_tokens_for_model(model_actual)
                            _assert_chat_lock_owned(lease)
                            answer = await kie_claude_answer(
                                user_text=user_payload,
                                system_prompt=system_prompt,
                                history=history[-history_limit:],
                                summary=summary[:summary_limit],
                                max_tokens=max_tokens,
                                thinking=bool(job.get("thinking", False if kie_claude_is_fable_model(model_actual) else True)),
                                image_bytes_list=image_bytes_list or None,
                                model=model_actual,
                                raise_on_error=kie_claude_is_fable_model(model_actual) and _job_charge_tokens(job) > 0,
                            )
                    except Exception as exc:
                        return await _settle_tg_chat_failure(
                            lease, job, stage="tg_provider_or_context_error", error=str(exc),
                        )

                    _assert_chat_lock_owned(lease)
                    state = await _save_tg_chat_answer(
                        lease,
                        job_id,
                        answer=answer,
                        memory_user=memory_user,
                        model_actual=model_actual,
                    )

            _assert_chat_lock_owned(lease)
            await add_tg_chat_turn(
                chat_id,
                user_id,
                user_text=memory_user,
                assistant_text=answer,
                turn_id=job_id,
                lock_key=lease.key,
                lock_token=lease.token,
            )
            _assert_chat_lock_owned(lease)
            delivered = await _deliver_tg_chat_answer(lease, job, state, answer)
            if not delivered:
                return False

            state["phase"] = "completed"
            state["notified"] = True
            # The result is no longer needed once delivery is confirmed; keep only the replay fence.
            state.pop("answer", None)
            state.pop("memory_user", None)
            await _write_tg_chat_job_state(lease, job_id, state)
            try:
                await log_free_usage_event_async(
                    source="telegram",
                    service="ChatGPT" if model_key == "openai" else kie_claude_display_name(model_actual),
                    model=model_actual or str(job.get("model") or ""),
                    mode="chat",
                    user_id=user_id,
                    telegram_user_id=user_id,
                    status="completed",
                    ref_id=job_id,
                    meta={
                        "kind": "tg_ai_chat",
                        "chat_id": chat_id,
                        "telegram_user_id": user_id,
                        "has_file": bool(job.get("file")),
                        "text_length": len(incoming_text or ""),
                    },
                )
            except Exception as exc:
                print(f"[chat_worker] usage event logging failed job={job_id}: {type(exc).__name__}", flush=True)
            print(f"[chat_worker] completed tg job={job_id} model={model_actual}", flush=True)
            return True
    finally:
        stop.set()
        try:
            await typing_task
        except Exception:
            pass


def _decode_image_bytes_list(items: Any) -> List[bytes]:
    """Backward compatibility for jobs queued before storage refs were introduced."""
    out: List[bytes] = []
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, str) or not item:
            continue
        try:
            out.append(base64.b64decode(item.encode("ascii"), validate=False))
        except Exception:
            continue
    return out


async def _load_image_bytes_from_storage_refs(items: Any) -> List[bytes]:
    out: List[bytes] = []
    if not isinstance(items, list):
        return out
    for item in items:
        if len(out) >= 4:
            break
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        content_type = str(item.get("content_type") or "").strip().lower()
        if kind and kind != "image" and not content_type.startswith("image/"):
            continue
        path = str(item.get("storage_path") or "").strip()
        if not path:
            continue
        bucket = str(item.get("storage_bucket") or CHAT_ATTACHMENTS_BUCKET).strip() or CHAT_ATTACHMENTS_BUCKET
        try:
            raw = await download_chat_attachment_bytes(bucket, path)
            if raw:
                out.append(raw)
        except Exception as exc:
            print(f"[chat_worker] failed to load image attachment {bucket}/{path}: {exc}", flush=True)
    return out


async def _workspace_gpt_image_urls(job: Dict[str, Any]) -> List[str]:
    refs = job.get("image_storage_refs") or []
    if not refs:
        encoded = (job.get("image_bytes_b64") or [])[:4]
        images = _decode_image_bytes_list(encoded)
        if len(images) != len(encoded):
            raise RuntimeError("Не удалось прочитать изображение. Прикрепите его ещё раз.")
        return [await kie_gpt_image_url(raw) for raw in images]

    urls = []
    for ref in refs[:4]:
        path = ref.get("storage_path") or ""
        url = ref.get("storage_url") or ""
        if path:
            bucket = ref.get("storage_bucket") or CHAT_ATTACHMENTS_BUCKET
            # An older job may have waited longer than its original signed URL.
            url = await create_signed_url(bucket, path) or url
            if not url.startswith("https://"):
                url = await kie_gpt_image_url(await download_chat_attachment_bytes(bucket, path))
        if not url.startswith("https://"):
            raise RuntimeError("Не удалось получить изображение. Прикрепите его ещё раз.")
        urls.append(workspace_storage_public_url(url))
    return urls


async def process_workspace_ai_chat_job(job: Dict[str, Any]) -> None:
    job_id = str(job.get("job_id") or "").strip()
    if not job_id:
        return
    await set_chat_job_status(job_id, status="processing")
    try:
        user_text = str(job.get("user_text") or "").strip()
        system_prompt = str(job.get("system_prompt") or "Ты полезный ассистент.").strip()
        history = job.get("history") if isinstance(job.get("history"), list) else []
        summary = str(job.get("summary") or "")
        mode = str(job.get("mode") or "chat")
        model_label = str(job.get("model_label") or job.get("model_actual") or "")
        model_actual = str(job.get("model_actual") or "").strip()
        max_tokens = int(job.get("max_tokens") or 900)
        temperature = float(job.get("temperature") or 0.6)
        attachments = job.get("attachments") if isinstance(job.get("attachments"), list) else []
        gpt_chat = mode == "chat" and not is_kie_claude_model(model_actual)
        if not gpt_chat:
            image_bytes_list = await _load_image_bytes_from_storage_refs(job.get("image_storage_refs"))
            if not image_bytes_list:
                image_bytes_list = _decode_image_bytes_list(job.get("image_bytes_b64"))

        if gpt_chat:
            if model_label and model_label != KIE_GPT_TITLE:
                # Requests accepted before the deploy may still name the retired model.
                system_prompt = system_prompt.replace(f"названием модели: {model_label}.", f"названием модели: {KIE_GPT_TITLE}.")
            model_actual, model_label = KIE_GPT_MODEL, KIE_GPT_TITLE
            image_urls = await _workspace_gpt_image_urls(job)
            answer = await kie_gpt_chat_answer(
                user_text=user_text, system_prompt=system_prompt, history=history,
                max_tokens=max_tokens, image_urls=image_urls,
            )
        elif mode == "chat":
            history_limit = kie_claude_history_messages_for_model(model_actual)
            summary_limit = kie_claude_summary_chars_for_model(model_actual)
            max_tokens = kie_claude_max_tokens_for_model(model_actual)
            answer = await kie_claude_answer(
                user_text=user_text,
                system_prompt=system_prompt,
                history=history[-history_limit:],
                summary=summary[:summary_limit],
                max_tokens=max_tokens,
                thinking=bool(job.get("thinking", False if kie_claude_is_fable_model(model_actual) else True)),
                image_bytes_list=image_bytes_list or None,
                model=model_actual,
                raise_on_error=kie_claude_is_fable_model(model_actual) and _job_charge_tokens(job) > 0,
            )
        else:
            answer = await openai_chat_answer(
                user_text=user_text,
                system_prompt=system_prompt,
                history=history,
                temperature=temperature,
                max_tokens=max_tokens,
                model=model_actual or None,
                image_bytes_list=image_bytes_list or None,
            )

        is_prompt = bool(job.get("is_prompt_builder") and str(answer or "").strip())
        await set_chat_job_status(
            job_id,
            status="completed",
            ok=True,
            answer=answer,
            mode=mode,
            model=model_label,
            resolved_model=model_actual,
            summary=summary,
            attachments=attachments,
            is_prompt=is_prompt,
        )
        workspace_uid = int(job.get("user_id") or 0) if str(job.get("user_id") or "").isdigit() else None
        await log_free_usage_event_async(
            source="site",
            service=kie_claude_display_name(model_actual) if is_kie_claude_model(model_actual) and mode == "chat" else "ChatGPT",
            model=model_actual or model_label,
            mode=mode,
            user_id=workspace_uid,
            workspace_account_id=workspace_uid,
            status="completed",
            ref_id=job_id,
            meta={
                "kind": "workspace_ai_chat",
                "workspace_user_id": workspace_uid,
                "attachments_count": len(attachments or []),
                "image_refs_count": len(image_urls) if gpt_chat else len(image_bytes_list),
                "is_prompt_builder": bool(is_prompt),
                "text_length": len(user_text or ""),
            },
        )
        print(f"[chat_worker] completed workspace job={job_id} model={model_actual}", flush=True)
    except Exception as exc:
        await _refund_paid_chat_job(job, stage="workspace_worker_exception", error=str(exc))
        await set_chat_job_status(job_id, status="failed", ok=False, error=str(exc))
        print(f"[chat_worker] failed workspace job={job_id}: {exc}", flush=True)



def _split_tg_text(text: str, limit: int = 4096) -> List[str]:
    """Split a Telegram text message into safe chunks without changing content."""
    raw = str(text or "")
    if not raw:
        return []
    safe_limit = max(1000, min(int(limit or 4096), 4096))
    if len(raw) <= safe_limit:
        return [raw]

    chunks: List[str] = []
    rest = raw
    while rest:
        if len(rest) <= safe_limit:
            chunks.append(rest)
            break

        cut = rest.rfind("\n", 0, safe_limit)
        if cut < int(safe_limit * 0.6):
            cut = rest.rfind(" ", 0, safe_limit)
        if cut < int(safe_limit * 0.6):
            cut = safe_limit

        chunks.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return [chunk for chunk in chunks if chunk]


def _fetch_broadcast_user_ids_sync() -> List[int]:
    """Read unique Telegram user ids from Supabase bot_users."""
    if sb is None:
        raise RuntimeError("Supabase не настроен (sb=None)")

    page_size = max(100, int(TG_BROADCAST_BATCH_SIZE or 1000))
    start = 0
    user_ids: List[int] = []
    seen: set[int] = set()

    while True:
        resp = (
            sb.table("bot_users")
            .select("telegram_user_id")
            .range(start, start + page_size - 1)
            .execute()
        )
        rows = getattr(resp, "data", None) or []
        if not rows:
            break

        for row in rows:
            try:
                raw_uid = row.get("telegram_user_id") if isinstance(row, dict) else None
                if raw_uid is None:
                    continue
                uid = int(raw_uid)
                if uid <= 0 or uid in seen:
                    continue
                seen.add(uid)
                user_ids.append(uid)
            except Exception:
                continue

        if len(rows) < page_size:
            break
        start += page_size

    return user_ids


async def _send_broadcast_message_to_user(client: httpx.AsyncClient, chat_id: int, text: str) -> Tuple[bool, str]:
    """Send broadcast text to one Telegram chat and return (ok, error)."""
    if not TG_API:
        return False, "TELEGRAM_BOT_TOKEN is not set"

    chunks = _split_tg_text(text)
    if not chunks:
        return False, "empty text"

    for chunk_index, chunk in enumerate(chunks, start=1):
        attempts = 0
        while True:
            attempts += 1
            try:
                response = await client.post(
                    f"{TG_API}/sendMessage",
                    json={"chat_id": int(chat_id), "text": chunk},
                )
                data = response.json() if response.content else {}
            except Exception as exc:
                if attempts < 3:
                    await asyncio.sleep(1.0 * attempts)
                    continue
                return False, f"request failed on part {chunk_index}: {exc}"

            if isinstance(data, dict) and data.get("ok"):
                break

            error_code = int(data.get("error_code") or response.status_code or 0) if isinstance(data, dict) else response.status_code
            description = str(data.get("description") or response.text or "unknown error") if isinstance(data, dict) else str(response.text or "unknown error")
            retry_after = 0
            if isinstance(data, dict):
                params = data.get("parameters") if isinstance(data.get("parameters"), dict) else {}
                try:
                    retry_after = int(params.get("retry_after") or 0)
                except Exception:
                    retry_after = 0

            if error_code == 429 and retry_after > 0 and attempts < 4:
                await asyncio.sleep(float(retry_after) + 0.5)
                continue

            if attempts < 2 and error_code >= 500:
                await asyncio.sleep(1.0)
                continue

            return False, f"telegram error {error_code}: {description}"

    return True, ""


async def process_tg_broadcast_job(job: Dict[str, Any]) -> None:
    job_id = str(job.get("job_id") or "")
    admin_chat_id = int(job.get("admin_chat_id") or job.get("chat_id") or 0)
    text = str(job.get("text") or "").strip()

    if admin_chat_id <= 0:
        print(f"[tg_broadcast] skipped job={job_id}: admin_chat_id is empty", flush=True)
        return
    if not text:
        await tg_send_message(admin_chat_id, "❌ Рассылка не запущена: пустой текст.")
        return

    await tg_send_message(admin_chat_id, "⏳ Начал рассылку...")

    try:
        user_ids = await asyncio.to_thread(_fetch_broadcast_user_ids_sync)
    except Exception as exc:
        await tg_send_message(admin_chat_id, f"❌ Не смог получить список пользователей для рассылки: {exc}")
        print(f"[tg_broadcast] failed to fetch users job={job_id}: {exc}", flush=True)
        return

    total = len(user_ids)
    if total <= 0:
        await tg_send_message(admin_chat_id, "⚠️ Пользователей для рассылки нет (bot_users пуст).")
        return

    sent = 0
    failed = 0
    error_examples: List[str] = []
    started_ts = time.time()

    timeout = httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=30.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        for idx, uid in enumerate(user_ids, start=1):
            ok, err = await _send_broadcast_message_to_user(client, uid, text)
            if ok:
                sent += 1
            else:
                failed += 1
                if len(error_examples) < 5:
                    error_examples.append(f"{uid}: {err}")

            if TG_BROADCAST_PROGRESS_EVERY > 0 and idx < total and idx % TG_BROADCAST_PROGRESS_EVERY == 0:
                await tg_send_message(
                    admin_chat_id,
                    f"📣 Рассылка в процессе: {idx}/{total}\n✅ Отправлено: {sent}\n❌ Ошибок: {failed}",
                )

            if TG_BROADCAST_DELAY_SEC > 0:
                await asyncio.sleep(TG_BROADCAST_DELAY_SEC)

    elapsed = max(0, int(time.time() - started_ts))
    report = (
        "📣 Рассылка завершена.\n"
        f"👥 Всего пользователей: {total}\n"
        f"✅ Отправлено: {sent}\n"
        f"❌ Ошибок: {failed}\n"
        f"⏱ Время: {elapsed} сек."
    )
    if error_examples:
        report += "\n\nПервые ошибки:\n" + "\n".join(error_examples)

    await tg_send_message(admin_chat_id, report)
    print(f"[tg_broadcast] completed job={job_id} total={total} sent={sent} failed={failed}", flush=True)


async def _notify_admins(text: str) -> None:
    if not ADMIN_IDS:
        return
    for admin_id in ADMIN_IDS:
        try:
            await tg_send_message(int(admin_id), text)
        except Exception as exc:
            print(f"[partner_worker] failed to notify admin={admin_id}: {exc}", flush=True)


def _resolve_partner_telegram_user_id(partner_user_id: int) -> int:
    uid = int(partner_user_id or 0)
    if uid <= 0 or sb is None:
        return 0

    # Partner accounting uses workspace_accounts.id when Telegram is linked to
    # a site account. Financial notifications are fail-closed: if this lookup
    # itself errors, never reinterpret partner_user_id as a Telegram id.
    try:
        res = (
            sb.table("workspace_accounts")
            .select("telegram_user_id")
            .eq("id", uid)
            .limit(1)
            .execute()
        )
        rows = getattr(res, "data", None) or []
    except Exception as exc:
        print(
            f"[partner_worker] payout status recipient lookup failed at workspace_accounts partner_user_id={uid}: {type(exc).__name__}",
            flush=True,
        )
        return 0

    # If the workspace account exists, only its explicit Telegram link is valid.
    # A present-but-unlinked workspace row must not fall through to legacy mode.
    if rows:
        tg_uid = int((rows[0] or {}).get("telegram_user_id") or 0)
        return tg_uid if tg_uid > 0 else 0

    # Legacy/bot-only partner profiles can use telegram_user_id directly, but
    # only after the workspace lookup succeeded and proved there is no account
    # with this id. Also verify that the Telegram user really exists in bot_users.
    try:
        res = (
            sb.table("bot_users")
            .select("telegram_user_id")
            .eq("telegram_user_id", uid)
            .limit(1)
            .execute()
        )
        row = (getattr(res, "data", None) or [None])[0]
        if row and int(row.get("telegram_user_id") or 0) == uid:
            return uid
    except Exception as exc:
        print(
            f"[partner_worker] payout status legacy recipient lookup failed partner_user_id={uid}: {type(exc).__name__}",
            flush=True,
        )
        return 0
    return 0


async def process_partner_event(job: Dict[str, Any]) -> None:
    kind = _job_kind(job)
    if kind == "partner_bind_referral":
        result = await asyncio.to_thread(
            lambda: bind_referral(
                referred_user_id=int(job.get("referred_user_id") or 0),
                ref_code=str(job.get("ref_code") or ""),
                source=str(job.get("source") or "telegram_start"),
                meta=job.get("meta") if isinstance(job.get("meta"), dict) else {},
            )
        )
        print(f"[partner_worker] bind result={result}", flush=True)
        return

    if kind == "partner_topup":
        if os.getenv("PARTNER_REWARDS_MODE", "rub").strip().lower() == "tokens":
            from app.services.partner_token_delivery import deliver_token_reward

            provider = str(job.get("payment_provider") or "").strip().lower()
            if provider not in {"tbank", "yookassa"}:
                raise RuntimeError("Partner token provider requires review")
            from billing_db import supabase
            from app.services.partner_cutover_lookup import resolve_payment

            if supabase is None:
                raise RuntimeError("Partner payment store unavailable")
            resolved = await asyncio.to_thread(
                resolve_payment, supabase, provider,
                str(job.get("source_payment_id") or ""),
                os.getenv("PARTNER_REWARD_CUTOVER_AT", ""),
            )
            if resolved.get("route") != "tokens":
                raise RuntimeError("Partner payment requires cutover review")
            result = await deliver_token_reward(provider, resolved["payment_id"])
            if not isinstance(result, dict) or result.get("ok") is not True:
                raise RuntimeError("Partner token delivery not confirmed")
            return
        if job.get("requires_token_routing"):
            raise RuntimeError("Recovered payment requires token routing")
        result = await asyncio.to_thread(
            lambda: apply_topup_event(
                referred_user_id=int(job.get("referred_user_id") or 0),
                source_payment_id=str(job.get("source_payment_id") or ""),
                payment_amount_rub=float(job.get("payment_amount_rub") or 0),
                purchased_tokens=int(job.get("purchased_tokens") or 0),
                payment_provider=str(job.get("payment_provider") or "unknown"),
                meta=job.get("meta") if isinstance(job.get("meta"), dict) else {},
            )
        )
        print(f"[partner_worker] topup result={result}", flush=True)
        # A returned business-level rejection is not a successful delivery.
        # Raise so the reliable consumer retains/retries the event and eventually
        # dead-letters it instead of marking the payment's partner event complete.
        if not isinstance(result, dict) or result.get("ok") is not True:
            reason = result.get("reason") if isinstance(result, dict) else "invalid_partner_rpc_response"
            raise RuntimeError(f"Partner top-up delivery was not confirmed: {reason}")
        return

    if kind == "partner_payout_created":
        payout = job.get("payout") if isinstance(job.get("payout"), dict) else {}
        if not payout:
            return
        amount = payout.get("amount_rub") or 0
        partner_user_id = payout.get("partner_user_id") or ""
        card_mask = payout.get("card_mask") or ""
        holder = payout.get("card_holder_name") or ""
        payout_id = payout.get("id") or ""
        text = (
            "💸 Новая заявка на выплату партнёрки\n\n"
            f"Партнёр user_id: {partner_user_id}\n"
            f"Сумма: {amount} ₽\n"
            f"Карта: {card_mask}\n"
            f"ФИО: {holder}\n"
            f"ID заявки: {payout_id}\n\n"
            "Открой админку партнёрских выплат и после ручного перевода нажми «Оплачено»."
        )
        await _notify_admins(text)
        print(f"[partner_worker] payout notification sent payout_id={payout_id}", flush=True)
        return

    if kind == "partner_payout_status":
        payout = job.get("payout") if isinstance(job.get("payout"), dict) else {}
        if not payout:
            return
        partner_user_id = int(payout.get("partner_user_id") or 0)
        tg_user_id = await asyncio.to_thread(_resolve_partner_telegram_user_id, partner_user_id)
        if tg_user_id <= 0:
            print(f"[partner_worker] payout status: telegram user not linked partner_user_id={partner_user_id}", flush=True)
            return

        payout_id = str(payout.get("id") or "")
        suffix = payout_id[-8:] if payout_id else "—"
        amount = float(payout.get("amount_rub") or 0)
        status = str(payout.get("status") or "").strip().lower()
        if status == "paid":
            text = f"✅ Выплата #{suffix} выполнена.\nСумма: {amount:g} ₽."
        elif status == "rejected":
            text = f"❌ Выплата #{suffix} отклонена.\nСумма: {amount:g} ₽."
            text += "\nПроверь доступный партнёрский баланс в кабинете."
        else:
            text = f"ℹ️ Статус выплаты #{suffix}: {status or 'обновлён'}.\nСумма: {amount:g} ₽."
        await tg_send_message(
            tg_user_id,
            text,
            reply_markup={"inline_keyboard": [[{"text": "🧾 История выплат", "callback_data": "partner_payout:history"}]]},
        )
        print(f"[partner_worker] payout status sent payout_id={payout_id} tg_user_id={tg_user_id} status={status}", flush=True)
        return

    print(f"[partner_worker] unsupported event kind={kind} job={job.get('job_id')}", flush=True)


async def _handle(job: Dict[str, Any]) -> Optional[bool]:
    kind = _job_kind(job)
    sem = _sem_for_job(job)
    async with sem:
        if kind == "tg_ai_chat":
            return await process_tg_ai_chat_job(job)
        if kind == "workspace_ai_chat":
            await process_workspace_ai_chat_job(job)
            return
        if kind == "tg_broadcast":
            await process_tg_broadcast_job(job)
            return
        if kind in {"partner_topup", "partner_bind_referral", "partner_payout_created", "partner_payout_status"}:
            await process_partner_event(job)
            return
        print(f"[chat_worker] skipped unsupported kind={kind} job={job.get('job_id')}", flush=True)


def _unique_queue_names(values: List[str]) -> List[str]:
    out: List[str] = []
    for value in values:
        clean = str(value or "").strip()
        if clean and clean not in out:
            out.append(clean)
    return out


def _observe_queue_task(task: asyncio.Task) -> None:
    """Retrieve background task exceptions so they never disappear silently."""
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        print(f"[chat_worker] background job failed: {type(exc).__name__}", flush=True)


async def _queue_loop(queue_name: str) -> None:
    """Listen to one legacy Redis list queue independently."""
    tasks: set[asyncio.Task] = set()
    while True:
        done = {task for task in tasks if task.done()}
        tasks -= done
        job = await dequeue_job(timeout_sec=10, queue_name=queue_name)
        if not job:
            continue
        task = asyncio.create_task(_handle(job))
        task.add_done_callback(_observe_queue_task)
        tasks.add(task)


async def _tg_chat_reliable_lease_heartbeat(
    queue_name: str,
    job: Dict[str, Any],
    stop: asyncio.Event,
) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=TG_CHAT_RELIABLE_TOUCH_SEC)
            return
        except asyncio.TimeoutError:
            pass
        owned = await touch_reliable_job(queue_name=queue_name, job=job)
        if owned is not True:
            raise RuntimeError(f"Telegram chat reliable lease is not confirmed job={job.get('job_id')}")


async def _tg_chat_reliable_worker_slot(queue_name: str, slot: int) -> None:
    """Consume Telegram AI chat jobs with Redis Streams ACK and stale-job recovery."""
    consumer = f"chat_worker:tg_chat:{os.getpid()}:{slot}:{uuid.uuid4().hex[:10]}"
    print(f"[chat_worker] Telegram AI chat reliable slot={slot} queue={queue_name}", flush=True)
    while True:
        stop = asyncio.Event()
        heartbeat: Optional[asyncio.Task] = None
        handler_task: Optional[asyncio.Task] = None
        try:
            job = await dequeue_reliable_job(
                queue_name=queue_name,
                consumer_name=consumer,
                timeout_sec=10,
                stale_after_sec=TG_CHAT_RELIABLE_STALE_SEC,
            )
            if not job:
                continue
            if _job_kind(job) != "tg_ai_chat":
                # These queues are dedicated to Telegram AI chat. Do not poison the stream with unknown payloads.
                owned = await touch_reliable_job(queue_name=queue_name, job=job)
                if owned is True:
                    await ack_reliable_job(queue_name=queue_name, job=job)
                print(f"[chat_worker] skipped unexpected Telegram chat queue job={job.get('job_id')}", flush=True)
                continue

            heartbeat = asyncio.create_task(_tg_chat_reliable_lease_heartbeat(queue_name, job, stop))
            handler_task = asyncio.create_task(_handle(job))
            done, _pending = await asyncio.wait(
                {handler_task, heartbeat},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if heartbeat in done:
                # A lease that cannot be confirmed must never be ACKed. Stop the old handler before recovery.
                try:
                    await heartbeat
                except Exception as exc:
                    print(f"[chat_worker] Telegram chat lease lost job={job.get('job_id')}: {type(exc).__name__}", flush=True)
                if handler_task and not handler_task.done():
                    handler_task.cancel()
                await asyncio.gather(handler_task, return_exceptions=True)
                handler_task = None
                heartbeat = None
                continue

            completed = await handler_task
            handler_task = None
            stop.set()
            if heartbeat:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
                heartbeat = None

            if completed is not True:
                print(f"[chat_worker] Telegram chat job remains pending job={job.get('job_id')}", flush=True)
                continue

            owned = await touch_reliable_job(queue_name=queue_name, job=job)
            if owned is not True:
                print(f"[chat_worker] Telegram chat ACK skipped; lease not confirmed job={job.get('job_id')}", flush=True)
                continue
            acked = await ack_reliable_job(queue_name=queue_name, job=job)
            print(f"[chat_worker] Telegram chat ACK job={job.get('job_id')} acked={bool(acked)}", flush=True)
        except asyncio.CancelledError:
            stop.set()
            for task in (handler_task, heartbeat):
                if task and not task.done():
                    task.cancel()
            await asyncio.gather(*(task for task in (handler_task, heartbeat) if task), return_exceptions=True)
            raise
        except Exception as exc:
            stop.set()
            for task in (handler_task, heartbeat):
                if task and not task.done():
                    task.cancel()
            await asyncio.gather(*(task for task in (handler_task, heartbeat) if task), return_exceptions=True)
            print(f"[chat_worker] Telegram reliable queue loop error queue={queue_name}: {type(exc).__name__}", flush=True)
            await asyncio.sleep(2.0)


async def _partner_events_lease_heartbeat(job: Dict[str, Any]) -> None:
    while True:
        await asyncio.sleep(PARTNER_EVENTS_RELIABLE_TOUCH_SEC)
        owned = await touch_reliable_job(queue_name=PARTNER_EVENTS_QUEUE_NAME, job=job)
        if owned is not True:
            raise RuntimeError(
                f"Partner events reliable lease not confirmed for job={job.get('job_id')}"
            )


async def _partner_events_worker_slot(slot: int, intake=None) -> None:
    from functools import partial
    from worker_intake import WorkerIntake

    controlled = intake is not None
    intake = intake if controlled else WorkerIntake()
    read_job = partial(intake.reliable, dequeue_reliable_job) if controlled else dequeue_reliable_job
    """Consume partner events with Redis Streams ACK/recovery semantics.

    Producers may continue writing to the legacy partner_events list: the
    reliable dequeue helper atomically promotes those jobs into the stream.
    """
    consumer = f"chat_worker:partner_events:{os.getpid()}:{slot}"
    print(
        f"[chat_worker] partner_events reliable slot={slot} "
        f"queue={PARTNER_EVENTS_QUEUE_NAME} dead_letter={PARTNER_EVENTS_DEAD_LETTER_QUEUE_NAME}",
        flush=True,
    )
    async for _ in intake.cycles("redis:partner"):
        job: Optional[Dict[str, Any]] = None
        heartbeat: Optional[asyncio.Task] = None
        handler_task: Optional[asyncio.Task] = None
        try:
            job = await read_job(
                queue_name=PARTNER_EVENTS_QUEUE_NAME,
                consumer_name=consumer,
                timeout_sec=10,
                stale_after_sec=PARTNER_EVENTS_RELIABLE_STALE_SEC,
            )
            if not job:
                continue

            job_id = str(job.get("job_id") or job.get("id") or "").strip()
            if not job_id:
                job_id = f"partner_event_{uuid.uuid4().hex}"
                job["job_id"] = job_id

            state = await get_reliable_job_state(
                queue_name=PARTNER_EVENTS_QUEUE_NAME,
                job_id=job_id,
            )
            terminal = str((state or {}).get("terminal") or "").strip().lower()
            if terminal in {"completed", "dead_lettered"}:
                await ack_reliable_job(queue_name=PARTNER_EVENTS_QUEUE_NAME, job=job)
                job = None
                continue

            heartbeat = asyncio.create_task(_partner_events_lease_heartbeat(job))
            handler_task = asyncio.create_task(_handle(job))
            done, _pending = await asyncio.wait(
                {handler_task, heartbeat},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if heartbeat in done:
                lease_exc = heartbeat.exception()
                if lease_exc is not None:
                    if handler_task and not handler_task.done():
                        handler_task.cancel()
                        try:
                            await handler_task
                        except asyncio.CancelledError:
                            pass
                    print(
                        f"[partner_worker] lease lost; previous handler stopped job={job_id}",
                        flush=True,
                    )
                    job = None
                    heartbeat = None
                    handler_task = None
                    continue

            await handler_task
            handler_task = None
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
                heartbeat = None

            # Confirm ownership once more after the handler finishes. A transient
            # Redis error or a reclaimed lease must leave the entry pending for
            # recovery; never write a terminal state or ACK on uncertain ownership.
            owned = await touch_reliable_job(queue_name=PARTNER_EVENTS_QUEUE_NAME, job=job)
            if owned is not True:
                print(
                    f"[partner_worker] completion skipped; lease not confirmed job={job_id}",
                    flush=True,
                )
                job = None
                continue

            await set_reliable_job_state(
                queue_name=PARTNER_EVENTS_QUEUE_NAME,
                job_id=job_id,
                updates={"terminal": "completed", "phase": "completed"},
                ttl_sec=30 * 24 * 3600,
            )
            acked = await ack_reliable_job(queue_name=PARTNER_EVENTS_QUEUE_NAME, job=job)
            print(
                f"[partner_worker] completed job={job_id} acked={bool(acked)}",
                flush=True,
            )
            job = None
        except asyncio.CancelledError:
            if heartbeat:
                heartbeat.cancel()
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            if job:
                try:
                    await asyncio.shield(
                        requeue_reliable_job(queue_name=PARTNER_EVENTS_QUEUE_NAME, job=job)
                    )
                except Exception as requeue_exc:
                    print(
                        f"[partner_worker] shutdown requeue failed job={job.get('job_id')}: "
                        f"{type(requeue_exc).__name__}",
                        flush=True,
                    )
            raise
        except Exception as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass

            if job:
                job_id = str(job.get("job_id") or job.get("id") or "").strip()
                try:
                    attempts = max(0, int(job.get("_partner_event_attempts") or 0)) + 1
                except (TypeError, ValueError):
                    attempts = 1
                job["_partner_event_attempts"] = attempts
                job["_partner_event_last_error"] = type(exc).__name__

                if attempts < PARTNER_EVENTS_MAX_ATTEMPTS:
                    delay = min(
                        PARTNER_EVENTS_RETRY_BASE_SEC * (2 ** (attempts - 1)),
                        PARTNER_EVENTS_RETRY_MAX_SEC,
                    )
                    try:
                        await asyncio.sleep(delay)
                        requeued = await requeue_reliable_job(
                            queue_name=PARTNER_EVENTS_QUEUE_NAME,
                            job=job,
                        )
                        if requeued:
                            print(
                                f"[partner_worker] retry queued job={job_id} "
                                f"attempt={attempts}/{PARTNER_EVENTS_MAX_ATTEMPTS} "
                                f"error={type(exc).__name__}",
                                flush=True,
                            )
                            job = None
                        else:
                            print(
                                f"[partner_worker] retry remains pending job={job_id} "
                                f"attempt={attempts} error={type(exc).__name__}",
                                flush=True,
                            )
                    except Exception as requeue_exc:
                        print(
                            f"[partner_worker] retry enqueue failed job={job_id} "
                            f"error={type(requeue_exc).__name__}; reliable lease remains pending",
                            flush=True,
                        )
                else:
                    original_job = {
                        key: value for key, value in job.items()
                        if not str(key).startswith("_reliable_")
                    }
                    dead_letter_job = {
                        "job_id": f"partner_dead_letter_{job_id}",
                        "kind": "partner_event_dead_letter",
                        "original_job": original_job,
                        "attempts": attempts,
                        "last_error_type": type(exc).__name__,
                        "failed_at": datetime.now(timezone.utc).isoformat(),
                    }
                    try:
                        await enqueue_reliable_job(
                            dead_letter_job,
                            queue_name=PARTNER_EVENTS_DEAD_LETTER_QUEUE_NAME,
                            dedupe_ttl_sec=0,
                        )
                        await set_reliable_job_state(
                            queue_name=PARTNER_EVENTS_QUEUE_NAME,
                            job_id=job_id,
                            updates={
                                "terminal": "dead_lettered",
                                "phase": "dead_lettered",
                                "attempts": attempts,
                                "last_error_type": type(exc).__name__,
                                "dead_letter_queue": PARTNER_EVENTS_DEAD_LETTER_QUEUE_NAME,
                            },
                            ttl_sec=30 * 24 * 3600,
                        )
                        acked = await ack_reliable_job(
                            queue_name=PARTNER_EVENTS_QUEUE_NAME,
                            job=job,
                        )
                        print(
                            f"[partner_worker] dead-lettered job={job_id} "
                            f"acked={bool(acked)} attempts={attempts}",
                            flush=True,
                        )
                        job = None
                    except Exception as dlq_exc:
                        print(
                            f"[partner_worker] dead-letter persistence failed job={job_id} "
                            f"error={type(dlq_exc).__name__}; reliable lease remains pending",
                            flush=True,
                        )
            else:
                print(f"[partner_worker] loop error: {type(exc).__name__}", flush=True)
            await asyncio.sleep(2.0)

async def _run_partner_token_refund_audit_once() -> Dict[str, Any]:
    enabled = os.getenv("PARTNER_TOKEN_REFUND_AUDIT_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}
    mode = os.getenv("PARTNER_REWARDS_MODE", "rub").strip().lower()
    if not enabled or mode != "tokens":
        return {"ok": True, "enabled": False, "checked": 0, "refreshed": 0, "failed": 0}

    # Use the existing Redis lease so multiple chat-worker replicas do not
    # issue duplicate provider status requests for the same refund-audit batch.
    async with _redis_lock("partner-token-refund-audit") as lease:
        _assert_chat_lock_owned(lease)
        from app.services.partner_refund_evidence import refresh_due_partner_token_evidence

        batch_size = max(1, min(int(os.getenv("PARTNER_TOKEN_REFUND_AUDIT_BATCH_SIZE", "25") or "25"), 100))
        result = await refresh_due_partner_token_evidence(limit=batch_size)
        _assert_chat_lock_owned(lease)
        return result


async def _partner_token_refund_audit_loop() -> None:
    while True:
        try:
            result = await _run_partner_token_refund_audit_once()
            if result.get("enabled"):
                print(
                    "[partner_refund_audit] "
                    f"checked={result.get('checked', 0)} "
                    f"refreshed={result.get('refreshed', 0)} "
                    f"failed={result.get('failed', 0)}",
                    flush=True,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(
                f"[partner_refund_audit] loop error: {type(exc).__name__}",
                flush=True,
            )

        try:
            interval = int(os.getenv("PARTNER_TOKEN_REFUND_AUDIT_INTERVAL_SEC", "120") or "120")
        except (TypeError, ValueError):
            interval = 120
        await asyncio.sleep(max(30, min(interval, 300)))


async def main() -> None:
    tg_chat_concurrency = {
        TG_CHAT_OPENAI_QUEUE_NAME: max(1, TG_CHAT_OPENAI_CONCURRENCY),
        TG_CHAT_CLAUDE_QUEUE_NAME: max(1, TG_CHAT_CLAUDE_CONCURRENCY),
        TG_CHAT_FABLE_QUEUE_NAME: max(1, TG_CHAT_FABLE_CONCURRENCY),
    }
    tg_chat_queue_names = set(tg_chat_concurrency)
    legacy_queues = [
        WORKSPACE_CHAT_OPENAI_QUEUE_NAME,
        WORKSPACE_CHAT_CLAUDE_QUEUE_NAME,
        WORKSPACE_CHAT_FABLE_QUEUE_NAME,
        TG_BROADCAST_QUEUE_NAME,
    ]
    queues = [
        queue_name for queue_name in _unique_queue_names(legacy_queues)
        if queue_name not in tg_chat_queue_names
    ]
    reliable_slots = [
        _tg_chat_reliable_worker_slot(queue_name, slot)
        for queue_name, concurrency in tg_chat_concurrency.items()
        for slot in range(concurrency)
    ]
    print(
        "[chat_worker] started "
        f"legacy_queues={queues} tg_reliable_queues={tg_chat_concurrency} "
        f"partner_events={PARTNER_EVENTS_QUEUE_NAME} "
        f"tg_openai={TG_CHAT_OPENAI_CONCURRENCY} tg_claude={TG_CHAT_CLAUDE_CONCURRENCY} tg_fable={TG_CHAT_FABLE_CONCURRENCY} "
        f"workspace_openai={WORKSPACE_CHAT_OPENAI_CONCURRENCY} workspace_claude={WORKSPACE_CHAT_CLAUDE_CONCURRENCY} workspace_fable={WORKSPACE_CHAT_FABLE_CONCURRENCY} "
        f"tg_broadcast={TG_BROADCAST_CONCURRENCY}",
        flush=True,
    )
    await asyncio.gather(
        *(_queue_loop(queue_name) for queue_name in queues),
        *reliable_slots,
        *((_partner_events_worker_slot(0), _partner_token_refund_audit_loop())
          if os.getenv("PARTNER_EVENTS_OWNER", "chat").strip() != "telegram" else ()),
    )


if __name__ == "__main__":
    from app.services.supabase_fallback import supabase_connection_fallback

    with supabase_connection_fallback(
        os.getenv("SUPABASE_URL", ""),
        os.getenv("CHAT_SUPABASE_FALLBACK_URL", ""),
        worker="chat_worker",
    ):
        asyncio.run(main())
