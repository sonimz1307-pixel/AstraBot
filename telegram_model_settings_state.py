"""Versioned, bounded Redis preferences for supported image models.

Optional Telegram handler integration is disabled by default. This stores only validated settings,
not generation drafts, prompts, files, balances, confirmation or charge state.
"""
import json
from typing import Optional
from uuid import uuid4

from gpt_image_26_kie import (
    ALLOWED_RATIOS as GPT_RATIOS,
    ALLOWED_QUALITIES as GPT_QUALITIES,
    ALLOWED_BACKGROUNDS as GPT_BACKGROUNDS,
    ALLOWED_FORMATS as GPT_FORMATS,
)
from nano_banana_3_kie import (
    KIE_CREDITS as NB3_RESOLUTIONS,
    ALLOWED_RATIOS as NB3_RATIOS,
    ALLOWED_FORMATS as NB3_FORMATS,
)
from queue_redis import get_redis

TTL_SECONDS = 7 * 24 * 3600
MAX_BYTES = 2048
VERSION = 1
SCHEMAS = {
    "gpt_image_2_kie_settings": {
        "resolution": {"2K", "4K"},
        "aspect_ratio": {"1:1", "4:3", "3:4", "16:9", "21:9", "9:16"},
    },
    "seedream_5_pro_settings": {
        "resolution": {"1K", "2K"},
        "aspect_ratio": {"1:1", "4:3", "3:4", "16:9", "9:16", "2:3", "3:2"},
    },
    "gpt_image_26_settings": {
        "aspect_ratio": GPT_RATIOS | {"match_input_image"},
        "quality": GPT_QUALITIES,
        "background": GPT_BACKGROUNDS,
        "output_format": GPT_FORMATS,
    },
    "nano_banana_3_settings": {
        "resolution": set(NB3_RESOLUTIONS),
        "aspect_ratio": NB3_RATIOS | {"match_input_image"},
        "background": {"auto", "opaque", "transparent"},
        "output_format": NB3_FORMATS,
    },
}


class SettingsConflict(RuntimeError):
    """The record changed or expired since it was read."""


class InvalidSettings(ValueError):
    """Unsupported or malformed settings; never silently restore corrupt state."""


def settings_key(chat_id: int, user_id: int) -> str:
    # Pilot is restricted to private chats; no shared/group namespace.
    if type(chat_id) is not int or type(user_id) is not int or user_id <= 0 or chat_id != user_id:
        raise InvalidSettings("private chat identity required")
    return f"astrabot:tg:model-settings:v1:{user_id}"


def snapshot_settings(state: dict) -> dict:
    if not isinstance(state, dict):
        raise InvalidSettings("state must be a mapping")
    result = {}
    for model, schema in SCHEMAS.items():
        if model not in state:
            continue
        source = state[model]
        if not isinstance(source, dict):
            raise InvalidSettings("invalid model settings")
        values = {}
        for field, allowed in schema.items():
            if field not in source:
                continue
            value = source[field]
            if not isinstance(value, str) or value not in allowed:
                raise InvalidSettings("invalid setting value")
            values[field] = value
        if values.get("background") == "transparent" and values.get("output_format") == "jpeg":
            raise InvalidSettings("transparent background cannot use JPEG")
        if values:
            result[model] = values
    return result


def _decode(raw: str) -> dict:
    try:
        if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_BYTES:
            raise InvalidSettings("invalid stored record size")
        record = json.loads(raw)
        if not isinstance(record, dict) or set(record) != {"version", "revision", "settings"}:
            raise InvalidSettings("invalid record schema")
        if type(record["version"]) is not int or record["version"] != VERSION:
            raise InvalidSettings("unsupported settings version")
        revision = record["revision"]
        if not isinstance(revision, str) or len(revision) != 32 or any(c not in "0123456789abcdef" for c in revision):
            raise InvalidSettings("invalid revision")
        if snapshot_settings(record["settings"]) != record["settings"]:
            raise InvalidSettings("unexpected stored fields")
        return record
    except (TypeError, KeyError, UnicodeError, json.JSONDecodeError) as exc:
        raise InvalidSettings("invalid stored record") from exc


async def load_settings(chat_id: int, user_id: int) -> Optional[dict]:
    key = settings_key(chat_id, user_id)
    redis = await get_redis()
    raw = await redis.get(key)
    # Only a true missing key is a fresh record. Redis errors propagate.
    return None if raw is None else _decode(raw)


async def save_settings(chat_id: int, user_id: int, state: dict, *, expected_revision: Optional[str]) -> dict:
    key = settings_key(chat_id, user_id)
    redis = await get_redis()
    raw = await redis.get(key)
    current = None if raw is None else _decode(raw)
    if (None if current is None else current["revision"]) != expected_revision:
        raise SettingsConflict("settings changed before save")
    record = {"version": VERSION, "revision": uuid4().hex, "settings": snapshot_settings(state)}
    encoded = json.dumps(record, separators=(",", ":"), ensure_ascii=True)
    if len(encoded.encode("utf-8")) > MAX_BYTES:
        raise InvalidSettings("settings record too large")
    # Compare exact stored content; a second writer or expiry cannot silently
    # overwrite the newer record. Missing is distinct from an empty reset.
    script = """
local current = redis.call('GET', KEYS[1])
if ARGV[1] == 'missing' then
    if current then return 0 end
else
    if not current or current ~= ARGV[2] then return 0 end
end
redis.call('SET', KEYS[1], ARGV[3], 'EX', ARGV[4])
return 1
"""
    changed = await redis.eval(
        script, 1, key, "missing" if raw is None else "present",
        raw or "", encoded, TTL_SECONDS,
    )
    if not changed:
        raise SettingsConflict("settings changed during save")
    return record


async def reset_settings(chat_id: int, user_id: int, *, expected_revision: Optional[str]) -> dict:
    # A reset creates a new revision, preventing an older writer from undoing
    # the reset during this record's TTL.
    return await save_settings(chat_id, user_id, {}, expected_revision=expected_revision)
