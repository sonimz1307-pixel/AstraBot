from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from typing import Any, Dict
from urllib.parse import parse_qsl


class TelegramWebAuthError(ValueError):
    pass


TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_LOGIN_MAX_AGE_SEC = int(os.getenv("TELEGRAM_LOGIN_MAX_AGE_SEC", "86400") or 86400)


ALLOWED_FIELDS = {
    "id",
    "first_name",
    "last_name",
    "username",
    "photo_url",
    "auth_date",
    "hash",
}


def validate_telegram_login_data(auth_data: Dict[str, Any], *, bot_token: str | None = None, max_age_seconds: int | None = None) -> Dict[str, Any]:
    token = (bot_token or TELEGRAM_BOT_TOKEN or "").strip()
    if not token:
        raise TelegramWebAuthError("TELEGRAM_BOT_TOKEN is not configured")

    raw = {k: v for k, v in (auth_data or {}).items() if k in ALLOWED_FIELDS and v not in (None, "")}
    if not raw:
        raise TelegramWebAuthError("Missing Telegram auth payload")

    their_hash = str(raw.pop("hash", "")).strip()
    if not their_hash:
        raise TelegramWebAuthError("Telegram auth payload has no hash")

    try:
        auth_date = int(raw.get("auth_date") or 0)
    except Exception:
        raise TelegramWebAuthError("Invalid auth_date")

    max_age = TELEGRAM_LOGIN_MAX_AGE_SEC if max_age_seconds is None else int(max_age_seconds)
    now_ts = int(time.time())
    if auth_date <= 0 or abs(now_ts - auth_date) > max_age:
        raise TelegramWebAuthError("Telegram auth data is expired")

    rows = [f"{k}={raw[k]}" for k in sorted(raw.keys())]
    data_check_string = "\n".join(rows)
    secret_key = hashlib.sha256(token.encode("utf-8")).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_hash, their_hash):
        raise TelegramWebAuthError("Telegram auth hash mismatch")

    try:
        user_id = int(raw.get("id") or 0)
    except Exception:
        user_id = 0
    if user_id <= 0:
        raise TelegramWebAuthError("Telegram auth payload has invalid id")

    return {
        "id": user_id,
        "first_name": str(raw.get("first_name") or ""),
        "last_name": str(raw.get("last_name") or ""),
        "username": str(raw.get("username") or "") or None,
        "photo_url": str(raw.get("photo_url") or "") or None,
        "auth_date": auth_date,
    }


def validate_telegram_init_data(raw: str, token: str, *, now: float | None = None) -> dict:
    pairs = parse_qsl(raw, keep_blank_values=True, max_num_fields=32)
    if not token or not pairs or len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("Откройте мини-приложение из Telegram-бота.")
    data = dict(pairs)
    signature = data.pop("hash", "")
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if len(signature) != 64 or not hmac.compare_digest(expected.encode(), signature.encode()):
        raise ValueError("Не удалось подтвердить вход через Telegram.")
    age = (time.time() if now is None else now) - int(data.get("auth_date") or 0)
    if not -60 <= age <= 86400:
        raise ValueError("Вход устарел. Заново откройте мини-приложение из бота.")
    user = json.loads(data.get("user") or "{}")
    if not isinstance(user, dict) or isinstance(user.get("id"), bool) or int(user.get("id") or 0) <= 0:
        raise ValueError("Пользователь Telegram не подтверждён.")
    return user
